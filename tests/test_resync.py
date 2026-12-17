from tests.conftest import FakeClock
from tests.helpers import build_relay, events, start_relay, stop_relay


async def test_initial_sync_loads_allowed_owners_only(world, clock):
    relay = await start_relay(world, clock)
    try:
        keys = sorted(r["key"] for r in relay.store.records())
        assert keys == [
            "Globex/service-config#73",
            "Initech/appPortal#11",
            "Initech/infra#229",
            "Initech/infra#230",
            "Initech/infra#252",
        ]
        assert relay.store.revision == 0 and not relay.store.ring
        assert relay.syncer.state.synced_at is not None
    finally:
        await stop_relay(relay)


async def test_resync_diff_emits_exact_events(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.set_labels(4, 229, ["LGTM", "extra"])
        world.close_pull(50, 11, merged=True)
        world.add_pull(210, 74, labels=["In review"])
        assert await relay.syncer.resync(initial=False) == "complete"
        got = [
            (e["type"], e.get("pull", e).get("key") if e["type"] != "resync.completed" else None)
            for e in events(relay)
        ]
        assert ("pull.upserted", "Initech/infra#229") in got
        assert ("pull.upserted", "Globex/service-config#74") in got
        removed = events(relay, "pull.removed")
        assert [(e["key"], e["reason"]) for e in removed] == [
            ("Initech/appPortal#11", "absent_in_resync")
        ]
        completed = events(relay, "resync.completed")[-1]
        assert (
            completed["outcome"] == "complete"
            and completed["upserted"] == 2
            and completed["removed"] == 1
        )
        revisions = [e["revision"] for e in events(relay)]
        assert revisions == list(range(1, len(revisions) + 1))
    finally:
        await stop_relay(relay)


async def test_repo_404_removes_its_prs(world, clock):
    relay = await start_relay(world, clock)
    try:
        del world.repos[50]
        world.pulls = {k: v for k, v in world.pulls.items() if k[0] != 50}
        await relay.syncer.resync(initial=False)
        assert [(e["key"], e["reason"]) for e in events(relay, "pull.removed")] == [
            ("Initech/appPortal#11", "not_found")
        ]
    finally:
        await stop_relay(relay)


async def test_repo_500_is_partial_and_keeps_records(world, clock):
    relay = await start_relay(world, clock)
    try:
        synced = relay.syncer.state.synced_at
        world.close_pull(4, 229)
        world.fail(r"/repos/Initech/infra/pulls\?", 500)
        clock._utc = clock._utc.replace(minute=30)
        task = __import__("asyncio").create_task(relay.syncer.resync(initial=False))
        await clock.advance(30)  # retry sleeps 2+4+8
        assert await task == "partial"
        assert relay.store.get((4, 229)) is not None
        assert relay.syncer.state.synced_at == synced  # partial never moves synced_at
        assert events(relay, "resync.completed")[-1]["failed_repos"] == ["Initech/infra"]
    finally:
        await stop_relay(relay)


async def test_null_entry_suppresses_removals(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.close_pull(4, 229)
        world.null_entries.add(4)
        await relay.syncer.resync(initial=False)
        assert relay.store.get((4, 229)) is not None
        world.null_entries.clear()
        await relay.syncer.resync(initial=False)
        assert relay.store.get((4, 229)) is None
    finally:
        await stop_relay(relay)


async def test_search_failure_is_resync_failed_and_changes_nothing(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.close_pull(4, 229)
        world.fail(r"/repos/issues/search", 401)
        assert await relay.syncer.resync(initial=False) == "failed"
        failed = events(relay, "resync.failed")[-1]
        assert failed["error"] == "unauthorized" and failed["consecutive_failures"] == 1
        assert relay.store.get((4, 229)) is not None
        assert relay.syncer.status() == "degraded"
    finally:
        await stop_relay(relay)


async def test_identity_mismatch_is_fatal(world):
    from forgejo_relay.sync import FatalIdentityError

    world.user_login = "someone-else"
    relay = build_relay(world, FakeClock())
    try:
        await relay.syncer.run()
    except FatalIdentityError as exc:
        assert str(exc) == "mismatch"
    else:
        raise AssertionError("expected FatalIdentityError")
    finally:
        await relay.forgejo.close()
