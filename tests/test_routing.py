import json

import pytest

from forgejo_relay.webhooks import WebhookRejected
from tests.conftest import FakeClock, fixture_body, webhook_headers
from tests.fakes.fake_forgejo import FakeForgejo, load_fixture
from tests.helpers import build_relay

PULL_FIXTURES = [
    ("pull_request", "pull_request.edited.json"),
    ("pull_request", "pull_request.closed.json"),
    ("pull_request_assign", "pull_request_assign.json"),
    ("pull_request_label", "pull_request_label.json"),
    ("pull_request_comment", "pull_request_comment.json"),
    ("pull_request_review_approved", "pull_request_review_approved.json"),
    ("pull_request_review_rejected", "pull_request_review_rejected.json"),
    ("pull_request_review_comment", "pull_request_review_comment.json"),
    ("pull_request_review_request", "pull_request_review_request.json"),
    ("pull_request_milestone", "pull_request_label.json"),
]


def _expected_key(name):
    payload = load_fixture("webhooks", name)
    number = payload["issue"]["number"] if "issue" in payload else payload["number"]
    return (payload["repository"]["id"], number)


@pytest.mark.parametrize("event_type,name", PULL_FIXTURES)
def test_pull_events_schedule_one_debounced_refresh(world, event_type, name):
    relay = build_relay(world, FakeClock())
    body = fixture_body(name)
    assert relay.webhooks.handle(webhook_headers(event_type, body, "d1"), body) == "accepted"
    key = _expected_key(name)
    pending = relay.syncer._pending
    assert list(pending) == [key]
    assert pending[key].due == pytest.approx(relay.syncer.clock.monotonic() + 1.0)
    assert pending[key].cause == {"source": "webhook", "event_type": event_type, "delivery": "d1"}
    assert relay.syncer._followups == {}
    assert world.request_log == []  # the handler never calls Forgejo


def test_comment_uses_issue_number():
    relay = build_relay(FakeForgejo(), FakeClock())
    body = fixture_body("pull_request_comment.json")
    payload = json.loads(body)
    assert "number" not in payload
    relay.webhooks.handle(webhook_headers("pull_request_comment", body), body)
    assert list(relay.syncer._pending) == [
        (payload["repository"]["id"], payload["issue"]["number"])
    ]


def test_sync_schedules_followup(world):
    relay = build_relay(world, FakeClock())
    body = fixture_body("pull_request_sync.json")
    relay.webhooks.handle(webhook_headers("pull_request_sync", body), body)
    key = _expected_key("pull_request_sync.json")
    now = relay.syncer.clock.monotonic()
    assert relay.syncer._pending[key].due == pytest.approx(now + 1.0)
    assert relay.syncer._followups[key].due == pytest.approx(now + 15.0)


async def test_push_to_base_branch_schedules_followups_for_matching_prs(world, clock):
    from tests.helpers import start_relay, stop_relay

    relay = await start_relay(world, clock)
    try:
        body = fixture_body("push.json", ref="refs/heads/main")  # repository id 4
        relay.webhooks.handle(webhook_headers("push", body), body)
        assert set(relay.syncer._followups) == {(4, 229), (4, 230), (4, 252)}
        other = fixture_body("push.json", ref="refs/heads/feature")
        relay.syncer._followups.clear()
        relay.webhooks.handle(webhook_headers("push", other), other)
        assert relay.syncer._followups == {}
    finally:
        await stop_relay(relay)


async def test_repository_deleted_removes_its_prs(world, clock):
    from tests.helpers import events, start_relay, stop_relay

    relay = await start_relay(world, clock)
    try:
        body = fixture_body("repository.deleted.json", **{"repository.id": 4})
        relay.webhooks.handle(webhook_headers("repository", body), body)
        removed = events(relay, "pull.removed")
        assert sorted(e["number"] for e in removed) == [229, 230, 252]
        assert {e["reason"] for e in removed} == {"repo_deleted"}
        created = fixture_body("repository.created.json")
        before = relay.store.revision
        relay.webhooks.handle(webhook_headers("repository", created), created)
        assert relay.store.revision == before
    finally:
        await stop_relay(relay)


def test_disallowed_owner_ignored(world):
    relay = build_relay(world, FakeClock())
    body = fixture_body("pull_request_label.json", **{"repository.owner.login": "forkful"})
    assert relay.webhooks.handle(webhook_headers("pull_request_label", body), body) == "ignored"
    assert relay.syncer._pending == {}


def test_duplicate_delivery_ignored(world):
    relay = build_relay(world, FakeClock())
    body = fixture_body("pull_request_label.json")
    relay.webhooks.handle(webhook_headers("pull_request_label", body, "same"), body)
    relay.syncer._pending.clear()
    assert (
        relay.webhooks.handle(webhook_headers("pull_request_label", body, "same"), body)
        == "duplicate"
    )
    assert relay.syncer._pending == {}
    assert relay.syncer.state.counters.duplicate_deliveries == 1


def test_unknown_event_ignored(world):
    relay = build_relay(world, FakeClock())
    body = fixture_body("pull_request_label.json")
    assert relay.webhooks.handle(webhook_headers("release", body), body) == "ignored"


@pytest.mark.parametrize(
    "headers_event,body,status,error",
    [
        (
            "pull_request_label",
            fixture_body("pull_request_label.json", number=None),
            400,
            "malformed_payload",
        ),
        ("pull_request_label", b"not json", 400, "malformed_payload"),
        (None, b"{}", 400, "missing_event_type"),
    ],
)
def test_bad_requests(world, headers_event, body, status, error):
    relay = build_relay(world, FakeClock())
    headers = webhook_headers(headers_event or "x", body)
    if headers_event is None:
        del headers["X-Forgejo-Event-Type"]
    with pytest.raises(WebhookRejected) as info:
        relay.webhooks.handle(headers, body)
    assert (info.value.status, info.value.error) == (status, error)
