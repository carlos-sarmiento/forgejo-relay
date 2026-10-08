from tests.conftest import fixture_body, webhook_headers
from tests.helpers import events, start_relay, stop_relay


def pr_label_body(repo_id, owner, name, number):
    return fixture_body(
        "pull_request_label.json",
        number=number,
        **{
            "repository.id": repo_id,
            "repository.owner.login": owner,
            "repository.full_name": f"{owner}/{name}",
        },
    )


async def test_initial_sync_request_count_matches_formula(world, clock):
    relay = await start_relay(world, clock)
    try:
        # 1 identity + search 1 page + 3 allowed repos with PRs + 5 open PRs' reviews
        assert len(world.request_log) == 1 + 1 + 3 + 5, world.request_log
        assert world.in_flight_max == 1
    finally:
        await stop_relay(relay)


async def test_webhook_burst_costs_two_requests(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.request_log.clear()
        world.set_labels(4, 229, ["LGTM", "burst"])
        body = pr_label_body(4, "Initech", "infra", 229)
        for i in range(20):
            relay.webhooks.handle(webhook_headers("pull_request_label", body, f"d{i}"), body)
        await clock.advance(0.5)
        assert world.request_log == []
        await clock.advance(1.0)
        assert world.count(r"/pulls/229\?") == 1 and world.count(r"/pulls/229/reviews") == 1
        assert len(world.request_log) == 2
        upserts = events(relay, "pull.upserted")
        assert len(upserts) == 1 and upserts[0]["changed_fields"] == ["labels"]
        assert upserts[0]["cause"]["event_type"] == "pull_request_label"
        assert world.in_flight_max == 1
    finally:
        await stop_relay(relay)


async def test_sync_event_costs_four_requests(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.request_log.clear()
        body = fixture_body("pull_request_sync.json", number=51)  # Globex/service-config, id 127
        relay.webhooks.handle(webhook_headers("pull_request_sync", body), body)
        await clock.advance(2)
        assert len(world.request_log) == 2
        await clock.advance(14)
        assert len(world.request_log) == 4
        assert world.in_flight_max == 1
    finally:
        await stop_relay(relay)


async def test_closed_via_webhook_removes(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.close_pull(4, 230, merged=True)
        body = pr_label_body(4, "Initech", "infra", 230)
        relay.webhooks.handle(webhook_headers("pull_request", body), body)
        await clock.advance(1.5)
        assert [(e["key"], e["reason"]) for e in events(relay, "pull.removed")] == [
            ("Initech/infra#230", "merged")
        ]
    finally:
        await stop_relay(relay)


async def test_new_pr_via_webhook_is_created(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.add_pull(4, 300, labels=["Not reviewed yet"])
        body = pr_label_body(4, "Initech", "infra", 300)
        relay.webhooks.handle(webhook_headers("pull_request", body), body)
        await clock.advance(1.5)
        created = events(relay, "pull.upserted")
        assert created and created[0]["change"] == "created"
        assert created[0]["pull"]["key"] == "Initech/infra#300"
    finally:
        await stop_relay(relay)


async def test_resync_loop_runs_every_300s(world, clock):
    relay = await start_relay(world, clock)
    try:
        await clock.advance(299)
        assert not events(relay, "resync.completed")
        await clock.advance(2)
        assert len(events(relay, "resync.completed")) == 1
    finally:
        await stop_relay(relay)
