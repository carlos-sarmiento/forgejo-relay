"""Initial sync, periodic resync and the debounced refresh worker."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .clock import Clock, iso_utc
from .forgejo import (
    ForgejoClient,
    ForgejoError,
    NotFound,
    PaginationCapExceeded,
    Unauthorized,
)
from .model import ProjectionError, project_pull, summarize_runs
from .store import Key, Store

log = logging.getLogger("forgejo_relay.sync")

RESYNC_INTERVAL_S = 300.0
STALE_AFTER_S = 900.0
REFRESH_DEBOUNCE_S = 1.0
FOLLOWUP_DELAY_S = 15.0
INITIAL_BACKOFF_S = (5.0, 10.0, 20.0, 40.0, 80.0, 160.0)

RESYNC_CAUSE = {"source": "resync", "event_type": None, "delivery": None}

# CI cache marker for a repository whose actions/runs endpoint answers 404.
_NO_ACTIONS: dict[str, Any] = {"state": "no-actions"}


class FatalIdentityError(Exception):
    """The configured token does not belong to the expected user (exit code 2)."""


@dataclass
class _Pending:
    due: float
    full_name: str | None
    cause: dict[str, Any]


@dataclass
class Counters:
    webhooks_accepted: int = 0
    webhooks_ignored: int = 0
    webhooks_rejected_signature: int = 0
    webhooks_rejected_other: int = 0
    duplicate_deliveries: int = 0
    refreshes: int = 0
    refresh_failures: int = 0
    resync_repairs_total: int = 0
    ci_fetches: int = 0
    ci_fetch_failures: int = 0


@dataclass
class SyncState:
    started_at: datetime
    synced_at: datetime | None = None
    last_webhook_at: datetime | None = None
    last_resync: dict[str, Any] | None = None
    last_resync_failed: bool = False
    consecutive_resync_failures: int = 0
    counters: Counters = field(default_factory=Counters)


class Syncer:
    def __init__(
        self,
        store: Store,
        forgejo: ForgejoClient,
        clock: Clock,
        allowed_owners: list[str],
        expected_username: str,
    ) -> None:
        self.store = store
        self.forgejo = forgejo
        self.clock = clock
        self.allowed = {owner.casefold() for owner in allowed_owners}
        self.expected_username = expected_username
        self.state = SyncState(started_at=clock.now_utc())
        self._pending: dict[Key, _Pending] = {}
        self._followups: dict[Key, _Pending] = {}
        self._wake = asyncio.Event()
        self._resync_lock = asyncio.Lock()
        # Head-commit CI summaries keyed by (repo_id, head_sha). A resync
        # re-reads a commit's runs only while its summary is still pending.
        self._ci: dict[tuple[int, str], dict[str, Any] | None] = {}
        # Bumped by refresh_head. A read that started before the bump must not
        # store its (older) answer, or it would undo the invalidation.
        self._ci_gen: dict[tuple[int, str], int] = {}

    # ----- status ------------------------------------------------------------

    def owner_allowed(self, owner: str | None) -> bool:
        return owner is not None and owner.casefold() in self.allowed

    def is_stale(self) -> bool:
        synced = self.state.synced_at
        if synced is None:
            return True
        return (self.clock.now_utc() - synced).total_seconds() > STALE_AFTER_S

    def status(self) -> str:
        if not self.store.ready:
            return "starting"
        if self.is_stale() or self.state.last_resync_failed:
            return "degraded"
        return "ready"

    # ----- scheduling (called from the webhook handler; never awaits) ---------

    def refresh(self, key: Key, delay: float, full_name: str | None, cause: dict[str, Any]) -> None:
        due = self.clock.monotonic() + delay
        pending = self._pending.get(key)
        if pending is None:
            self._pending[key] = _Pending(due, full_name, cause)
        else:
            pending.due = min(pending.due, due)
            pending.full_name = full_name or pending.full_name
            pending.cause = cause
        self._wake.set()

    def followup(
        self, key: Key, delay: float, full_name: str | None, cause: dict[str, Any]
    ) -> None:
        due = self.clock.monotonic() + delay
        existing = self._followups.get(key)
        if existing is None:
            self._followups[key] = _Pending(due, full_name, cause)
        else:
            existing.due = max(existing.due, due)
            existing.full_name = full_name or existing.full_name
            existing.cause = cause
        self._wake.set()

    def refresh_head(
        self, repo_id: int, head_sha: str, full_name: str | None, cause: dict[str, Any]
    ) -> int:
        """Forget the commit's CI summary and mark every PR with that head dirty."""
        key = (repo_id, head_sha)
        self._ci.pop(key, None)
        self._ci_gen[key] = self._ci_gen.get(key, 0) + 1
        marked = 0
        for record in self.store.records_of_repo(repo_id):
            if record.get("head_sha") == head_sha:
                self.refresh((repo_id, record["number"]), REFRESH_DEBOUNCE_S, full_name, cause)
                marked += 1
        return marked

    async def _ci_for(
        self, full_name: str, repo_id: int, head_sha: str | None, poll: bool
    ) -> dict[str, Any] | None:
        """Head-commit CI summary.

        A cached final summary (or a repository without Actions) is reused.
        With poll, a cached "no runs yet" or pending summary is re-read; that
        is how a resync repairs a missed action_run webhook. A read failure
        keeps the last known summary.
        """
        if not head_sha:
            return None
        key = (repo_id, head_sha)
        cached = self._ci.get(key)
        if cached is _NO_ACTIONS:
            return None
        if key in self._ci and (not poll or (cached is not None and cached["state"] != "pending")):
            return cached
        self.state.counters.ci_fetches += 1
        generation = self._ci_gen.get(key, 0)
        try:
            runs = await self.forgejo.list_head_runs(full_name, head_sha)
        except NotFound:
            # Actions disabled for the repository: remember, do not re-poll.
            if self._ci_gen.get(key, 0) == generation:
                self._ci[key] = _NO_ACTIONS
            return None
        except (ForgejoError, ValueError) as exc:
            log.warning("ci read failed repo=%s sha=%s detail=%s", full_name, head_sha[:12], exc)
            self.state.counters.ci_fetch_failures += 1
            return cached
        summary = summarize_runs(runs, head_sha)
        if self._ci_gen.get(key, 0) == generation:
            self._ci[key] = summary
        return summary

    def _prune_ci(self) -> None:
        live = {(record["repo_id"], record["head_sha"]) for record in self.store.records()}
        for key in [key for key in self._ci if key not in live]:
            del self._ci[key]
        for key in [key for key in self._ci_gen if key not in live]:
            del self._ci_gen[key]

    def remove_repo(self, repo_id: int, cause: dict[str, Any]) -> None:
        self.store.remove_repo(repo_id, self.forgejo.next_seq(), "repo_deleted", cause)

    # ----- main task -----------------------------------------------------------

    async def run(self) -> None:
        await self._identity_check()
        await self._initial_sync()
        self.store.mark_ready()
        log.info("relay ready epoch=%s pulls=%d", self.store.epoch, len(self.store))
        await asyncio.gather(self._refresh_worker(), self._resync_loop())

    async def _identity_check(self) -> None:
        attempt = 0
        while True:
            try:
                user = await self.forgejo.get_user()
            except Unauthorized as exc:
                raise FatalIdentityError(str(exc.status)) from None
            except ForgejoError as exc:
                delay = INITIAL_BACKOFF_S[min(attempt, len(INITIAL_BACKOFF_S) - 1)]
                log.warning("identity check failed, retrying in %ss: %s", delay, exc)
                attempt += 1
                await self.clock.sleep(delay if attempt <= len(INITIAL_BACKOFF_S) else 300.0)
                continue
            login = str(user.get("login") or "")
            if login.casefold() != self.expected_username.casefold():
                raise FatalIdentityError("mismatch")
            return

    async def _initial_sync(self) -> None:
        attempt = 0
        while True:
            outcome = await self.resync(initial=True)
            if outcome in ("complete", "partial"):
                return
            delay = INITIAL_BACKOFF_S[attempt] if attempt < len(INITIAL_BACKOFF_S) else 300.0
            attempt += 1
            log.warning("initial sync failed, retrying in %ss", delay)
            await self.clock.sleep(delay)

    async def _resync_loop(self) -> None:
        while True:
            await self.clock.sleep(RESYNC_INTERVAL_S)
            try:
                await self.resync(initial=False)
            except Exception:  # never let the loop die
                log.exception("resync crashed")

    # ----- resync -----------------------------------------------------

    async def resync(self, initial: bool) -> str:
        async with self._resync_lock:
            return await self._resync(initial)

    async def _resync(self, initial: bool) -> str:
        store = self.store
        store.purge_tombstones()
        started = self.clock.now_utc()
        started_mono = self.clock.monotonic()
        requests_before = self.forgejo.requests
        upserted = removed = 0

        def finish_common() -> dict[str, Any]:
            return {
                "started_at": iso_utc(started),
                "duration_ms": int((self.clock.monotonic() - started_mono) * 1000),
                "requests": self.forgejo.requests - requests_before,
            }

        try:
            found, _total = await self.forgejo.search_open_pulls()
        except (ForgejoError, ValueError) as exc:
            if isinstance(exc, Unauthorized):
                error = "unauthorized"
            elif isinstance(exc, PaginationCapExceeded):
                error = "pagination_cap_exceeded"
            else:
                error = "search_failed"
            self.state.consecutive_resync_failures += 1
            self.state.last_resync_failed = True
            data = {
                "error": error,
                **finish_common(),
                "consecutive_failures": self.state.consecutive_resync_failures,
            }
            self.state.last_resync = {"type": "resync.failed", **data}
            log.warning("resync failed error=%s detail=%s", error, exc)
            if not initial:
                store.emit("resync.failed", data)
            return "failed"

        repos: dict[int, str] = {}
        for record in store.records():
            repos[record["repo_id"]] = record["repo_full_name"]
        for issue in found:
            repo = (issue or {}).get("repository") or {}
            if repo.get("id") is None or not self.owner_allowed(repo.get("owner")):
                continue
            repos[int(repo["id"])] = repo.get("full_name") or repos.get(int(repo["id"]), "")

        failed_repos: list[str] = []
        failed_pulls: list[str] = []
        for repo_id, full_name in sorted(repos.items(), key=lambda item: item[1].casefold()):
            try:
                listing, listing_seq = await self.forgejo.list_open_pulls(full_name)
            except NotFound:
                seq = self.forgejo.next_seq()
                removed += store.remove_repo(repo_id, seq, "not_found", RESYNC_CAUSE)
                continue
            except (ForgejoError, ValueError) as exc:
                log.warning("resync repo failed repo=%s detail=%s", full_name, exc)
                failed_repos.append(full_name)
                continue
            had_nulls = any(pull is None for pull in listing)
            seen: set[Key] = set()
            for pull in listing:
                if pull is None or pull.get("state") != "open":
                    continue
                number = pull.get("number")
                try:
                    reviews = await self.forgejo.list_reviews(full_name, int(number))
                    head_sha = (pull.get("head") or {}).get("sha") or None
                    ci = await self._ci_for(full_name, repo_id, head_sha, poll=True)
                    record = project_pull(pull, reviews, ci)
                except (ForgejoError, ProjectionError, ValueError, TypeError) as exc:
                    log.warning("resync pull failed pull=%s#%s detail=%s", full_name, number, exc)
                    failed_pulls.append(f"{full_name}#{number}")
                    if isinstance(number, int):
                        seen.add((repo_id, number))
                    continue
                if record["repo_id"] != repo_id:
                    continue
                seen.add((repo_id, record["number"]))
                upserted += store.upsert(record, listing_seq, RESYNC_CAUSE)
            if not had_nulls:
                for record in store.records_of_repo(repo_id):
                    key = (repo_id, record["number"])
                    if key not in seen:
                        removed += store.remove(key, listing_seq, "absent_in_resync", RESYNC_CAUSE)

        self._prune_ci()
        outcome = "complete" if not failed_repos and not failed_pulls else "partial"
        if outcome == "complete":
            self.state.synced_at = self.clock.now_utc()
        self.state.consecutive_resync_failures = 0
        self.state.last_resync_failed = False
        data = {
            "outcome": outcome,
            "synced_at": iso_utc(self.state.synced_at),
            **finish_common(),
            "pulls": len(store),
            "upserted": upserted,
            "removed": removed,
            "failed_repos": failed_repos,
            "failed_pulls": failed_pulls,
        }
        self.state.last_resync = {"type": "resync.completed", **data}
        if not initial:
            self.state.counters.resync_repairs_total += upserted + removed
            store.emit("resync.completed", data)
        log.info(
            "resync %s pulls=%d upserted=%d removed=%d requests=%d",
            outcome,
            len(store),
            upserted,
            removed,
            data["requests"],
        )
        return outcome

    # ----- refresh worker ----------------------------------------------

    def _promote_followups(self, now: float) -> None:
        for key in [key for key, item in self._followups.items() if item.due <= now]:
            item = self._followups.pop(key)
            self.refresh(key, 0.0, item.full_name, item.cause)

    def _next_due(self) -> float | None:
        dues = [item.due for item in self._pending.values()]
        dues += [item.due for item in self._followups.values()]
        return min(dues) if dues else None

    async def _refresh_worker(self) -> None:
        while True:
            now = self.clock.monotonic()
            self._promote_followups(now)
            ready = [(item.due, key) for key, item in self._pending.items() if item.due <= now]
            if ready:
                ready.sort()
                key = ready[0][1]
                item = self._pending.pop(key)
                try:
                    await self.refresh_now(key, item.full_name, item.cause)
                except Exception:
                    log.exception("refresh crashed key=%s", key)
                    self.state.counters.refresh_failures += 1
                continue
            self._wake.clear()
            next_due = self._next_due()
            timeout = None if next_due is None else max(0.0, next_due - now)
            await self._wait(timeout)

    async def _wait(self, timeout: float | None) -> None:
        if timeout is None:
            await self._wake.wait()
            return
        waiter = asyncio.ensure_future(self._wake.wait())
        sleeper = asyncio.ensure_future(self.clock.sleep(timeout))
        try:
            await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
            sleeper.cancel()

    async def refresh_now(self, key: Key, full_name: str | None, cause: dict[str, Any]) -> None:
        repo_id, number = key
        if full_name is None:
            record = self.store.get(key)
            if record is None:
                return
            full_name = record["repo_full_name"]
        self.state.counters.refreshes += 1
        try:
            pull, seq = await self.forgejo.get_pull(full_name, number)
        except NotFound as exc:
            self.store.remove(key, getattr(exc, "seq", self.forgejo.next_seq()), "not_found", cause)
            return
        except ForgejoError as exc:
            log.warning("refresh failed key=%s detail=%s", key, exc)
            self.state.counters.refresh_failures += 1
            return
        base_repo = ((pull.get("base") or {}).get("repo")) or {}
        if base_repo.get("id") != repo_id:
            self.store.remove(key, seq, "not_found", cause)
            return
        if pull.get("merged") is True:
            self.store.remove(key, seq, "merged", cause)
            return
        if pull.get("state") != "open":
            self.store.remove(key, seq, "closed", cause)
            return
        try:
            reviews = await self.forgejo.list_reviews(full_name, number)
            head_sha = (pull.get("head") or {}).get("sha") or None
            ci = await self._ci_for(full_name, repo_id, head_sha, poll=False)
            record = project_pull(pull, reviews, ci)
        except (ForgejoError, ProjectionError, ValueError, TypeError) as exc:
            log.warning("refresh reviews failed key=%s detail=%s", key, exc)
            self.state.counters.refresh_failures += 1
            return
        self.store.upsert(record, seq, cause)
