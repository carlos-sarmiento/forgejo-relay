import asyncio

from tests.conftest import settle
from tests.helpers import events, start_relay, stop_relay


async def test_listing_started_before_close_cannot_resurrect(world, clock):
    relay = await start_relay(world, clock)
    try:
        # Hold Forgejo so the resync listing for infra is issued, then
        # close PR 229 and let a refresh observe the close AFTER the listing.
        world.hold = asyncio.Event()
        resync = asyncio.create_task(relay.syncer.resync(initial=False))
        await settle()
        pull_listing = world.pulls[(4, 229)]  # listing will still contain it
        world.hold.set()
        world.hold = None
        await settle()
        # Simulate: the refresh saw the close with a newer sequence number.
        seq = relay.forgejo.next_seq()
        relay.store.remove(
            (4, 229),
            seq,
            "closed",
            {"source": "webhook", "event_type": "pull_request", "delivery": None},
        )
        await resync
        assert relay.store.get((4, 229)) is None
        assert pull_listing["state"] == "open"
        assert [e["reason"] for e in events(relay, "pull.removed")] == ["closed"]
    finally:
        await stop_relay(relay)


async def test_older_refresh_loses_to_newer_listing(world, clock):
    relay = await start_relay(world, clock)
    try:
        cause = {"source": "webhook", "event_type": "x", "delivery": None}
        old_seq = relay.forgejo.next_seq()
        world.set_labels(4, 229, ["fresh"])
        await relay.syncer.resync(initial=False)  # listing seq > old_seq
        stale = dict(relay.store.get((4, 229)))
        stale["labels"] = [{"id": 1, "name": "stale", "color": "000000", "exclusive": False}]
        assert not relay.store.upsert(stale, old_seq, cause)
        assert [x["name"] for x in relay.store.get((4, 229))["labels"]] == ["fresh"]
    finally:
        await stop_relay(relay)
