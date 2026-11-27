"""Head-commit CI summary: projection, refresh triggers and resync polling."""

import copy

from forgejo_relay.model import summarize_runs
from tests.conftest import fixture_body, webhook_headers
from tests.helpers import events, start_relay, stop_relay

SHA = "a" * 40


def run(run_id, status, workflow="check.yml", stopped="0001-01-01T00:00:00Z", sha=SHA):
    return {
        "id": run_id,
        "workflow_id": workflow,
        "commit_sha": sha,
        "status": status,
        "stopped": stopped,
    }


def test_summary_is_none_without_runs_or_head():
    assert summarize_runs([], SHA) is None
    assert summarize_runs([run(1, "success", stopped="2026-11-26T18:00:00Z")], None) is None
    assert summarize_runs([run(1, "success", sha="b" * 40)], SHA) is None


def test_summary_pending_while_any_latest_run_is_not_done():
    runs = [run(2, "running"), run(1, "success", "publish.yml", "2026-11-26T18:00:00Z")]
    assert summarize_runs(runs, SHA) == {
        "state": "pending",
        "finished_at": None,
        "runs": 2,
        "failed": 0,
    }
    assert summarize_runs([run(1, "waiting")], SHA)["state"] == "pending"
    assert summarize_runs([run(1, "blocked")], SHA)["state"] == "pending"


def test_summary_finishes_at_the_latest_stop_of_each_workflows_latest_run():
    runs = [
        run(3, "success", "check.yml", "2026-11-26T18:21:24Z"),
        run(4, "success", "publish.yml", "2026-11-26T12:21:27-06:00"),
        run(1, "failure", "check.yml", "2026-11-26T19:00:00Z"),  # superseded rerun
    ]
    assert summarize_runs(runs, SHA) == {
        "state": "success",
        "finished_at": "2026-11-26T18:21:27Z",
        "runs": 2,
        "failed": 0,
    }


def test_summary_failure_when_a_latest_run_failed_or_was_cancelled():
    done = "2026-11-26T18:00:00Z"
    assert summarize_runs([run(1, "failure", stopped=done)], SHA)["state"] == "failure"
    assert summarize_runs([run(1, "cancelled", stopped=done)], SHA)["state"] == "failure"
    skipped = summarize_runs([run(1, "skipped", stopped=done), run(2, "success", "b", done)], SHA)
    assert skipped["state"] == "success"


def test_summary_counts_failed_runs_even_while_others_still_run():
    done = "2026-11-26T18:00:00Z"
    runs = [
        run(5, "running", "publish.yml"),
        run(4, "failure", "check.yml", done),
        run(3, "cancelled", "lint.yml", done),
        run(2, "success", "docs.yml", done),
        run(1, "failure", "publish.yml", done),  # superseded by the running rerun
    ]
    assert summarize_runs(runs, SHA) == {
        "state": "pending",
        "finished_at": None,
        "runs": 4,
        "failed": 2,
    }
    finished = summarize_runs([run(2, "failure", "a", done), run(1, "success", "b", done)], SHA)
    assert (finished["state"], finished["failed"]) == ("failure", 1)


async def test_initial_sync_publishes_ci(world, clock):
    world.add_run(4, SHA, status="success", stopped="2026-11-26T18:21:24Z")
    relay = await start_relay(world, clock)
    try:
        record = relay.store.get((4, 229))
        assert record["ci"] == {
            "state": "success",
            "finished_at": "2026-11-26T18:21:24Z",
            "runs": 1,
            "failed": 0,
        }
        assert relay.store.get((50, 11))["ci"] is None  # appPortal: no Actions
    finally:
        await stop_relay(relay)


async def test_action_run_webhook_refreshes_prs_with_that_head(world, clock):
    pending = world.add_run(4, SHA, status="running")
    relay = await start_relay(world, clock)
    try:
        assert relay.store.get((4, 229))["ci"]["state"] == "pending"
        pending.update(status="success", stopped="2026-11-26T18:21:24Z")
        world.request_log.clear()
        body = fixture_body("action_run_success.json")
        outcome = relay.webhooks.handle(webhook_headers("action_run_success", body, "r1"), body)
        assert outcome == "accepted"
        assert world.request_log == []  # the handler never calls Forgejo
        await clock.advance(1.5)
        assert world.count(r"/infra/actions/runs") == 1  # one read for the shared head
        for number in (229, 230, 252):
            assert relay.store.get((4, number))["ci"]["finished_at"] == "2026-11-26T18:21:24Z"
        upserts = events(relay, "pull.upserted")
        assert upserts and all(event["changed_fields"] == ["ci"] for event in upserts)
        assert upserts[0]["cause"]["event_type"] == "action_run_success"
    finally:
        await stop_relay(relay)


async def test_action_run_webhook_for_other_commits_or_owners_is_ignored(world, clock):
    relay = await start_relay(world, clock)
    try:
        world.request_log.clear()
        other = fixture_body("action_run_success.json", **{"run.commit_sha": "c" * 40})
        assert (
            relay.webhooks.handle(webhook_headers("action_run_failure", other), other) == "ignored"
        )
        foreign = fixture_body(
            "action_run_success.json",
            **{"run.repository.owner.login": "forkful", "run.repository.id": 900},
        )
        assert relay.webhooks.handle(webhook_headers("action_run_recover", foreign), foreign) == (
            "ignored"
        )
        await clock.advance(1.5)
        assert world.count(r"/actions/runs") == 0
    finally:
        await stop_relay(relay)


async def test_resync_polls_pending_ci_until_it_finishes(world, clock):
    pending = world.add_run(4, SHA, status="running")
    relay = await start_relay(world, clock)
    try:
        pending.update(status="failure", stopped="2026-11-26T18:30:00Z")
        await relay.syncer.resync(initial=False)
        assert relay.store.get((4, 229))["ci"] == {
            "state": "failure",
            "finished_at": "2026-11-26T18:30:00Z",
            "runs": 1,
            "failed": 1,
        }
    finally:
        await stop_relay(relay)


async def test_webhook_during_an_in_flight_resync_read_is_not_undone(world, clock):
    # appPortal has one open PR, so the racing read is the last one for its head.
    pending = world.add_run(50, SHA, status="running")
    relay = await start_relay(world, clock)
    try:
        assert relay.store.get((50, 11))["ci"]["state"] == "pending"
        read = relay.forgejo.list_head_runs
        body = fixture_body(
            "action_run_success.json",
            **{
                "run.repository.id": 50,
                "run.repository.name": "appPortal",
                "run.repository.full_name": "Initech/appPortal",
            },
        )

        async def racing_read(full_name, head_sha):
            # Answered while the run was still going; the run then finishes and
            # its webhook lands before this answer is stored.
            runs = copy.deepcopy(await read(full_name, head_sha))
            if full_name == "Initech/appPortal":
                pending.update(status="success", stopped="2026-11-26T18:21:24Z")
                relay.webhooks.handle(webhook_headers("action_run_success", body, "race"), body)
            return runs

        relay.forgejo.list_head_runs = racing_read
        await relay.syncer.resync(initial=False)
        relay.forgejo.list_head_runs = read
        world.request_log.clear()
        await clock.advance(1.5)  # the webhook's debounced refresh
        # The refresh re-reads instead of reusing the resync's stale answer.
        assert world.count(r"/appPortal/actions/runs") == 1
        assert relay.store.get((50, 11))["ci"]["state"] == "success"
    finally:
        await stop_relay(relay)


async def test_ci_read_failure_keeps_the_last_summary(world, clock):
    pending = world.add_run(4, SHA, status="running")
    relay = await start_relay(world, clock)
    try:
        world.fail(r"/infra/actions/runs", 400)
        pending.update(status="success", stopped="2026-11-26T18:30:00Z")
        outcome = await relay.syncer.resync(initial=False)
        assert outcome == "complete"
        assert relay.store.get((4, 229))["ci"]["state"] == "pending"
        # infra's three PRs share the head; each retries the failed read.
        assert relay.syncer.state.counters.ci_fetch_failures == 3
    finally:
        await stop_relay(relay)
