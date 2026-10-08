from __future__ import annotations

import asyncio
from dataclasses import dataclass

from forgejo_relay.forgejo import ForgejoClient
from forgejo_relay.store import Store
from forgejo_relay.sync import Syncer
from forgejo_relay.webhooks import WebhookProcessor
from tests.conftest import WEBHOOK_SECRET, FakeClock, settle
from tests.fakes.fake_forgejo import FakeForgejo


@dataclass
class Relay:
    store: Store
    forgejo: ForgejoClient
    syncer: Syncer
    webhooks: WebhookProcessor
    task: asyncio.Task | None = None


def build_relay(world: FakeForgejo, clock: FakeClock) -> Relay:
    store = Store(clock)
    forgejo = ForgejoClient("http://forgejo.test", "relay-read-token", clock, world.transport)
    syncer = Syncer(store, forgejo, clock, ["Initech", "Globex", "ci-bot"], "ci-bot")
    return Relay(store, forgejo, syncer, WebhookProcessor(WEBHOOK_SECRET, syncer))


async def start_relay(world: FakeForgejo, clock: FakeClock) -> Relay:
    relay = build_relay(world, clock)
    relay.task = asyncio.create_task(relay.syncer.run())
    for _ in range(200):
        await settle()
        if relay.store.ready:
            break
    assert relay.store.ready, "relay did not become ready"
    return relay


async def stop_relay(relay: Relay) -> None:
    if relay.task:
        relay.task.cancel()
        try:
            await relay.task
        except (asyncio.CancelledError, Exception):
            pass
    await relay.forgejo.close()


def events(relay: Relay, kind: str | None = None) -> list[dict]:
    return [e.data for e in relay.store.ring if kind is None or e.type == kind]
