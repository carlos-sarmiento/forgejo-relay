import copy

from forgejo_relay.model import project_pull
from forgejo_relay.store import Store
from tests.conftest import FakeClock
from tests.fakes.fake_forgejo import load_fixture

CAUSE = {"source": "resync", "event_type": None, "delivery": None}


def record(labels=("LGTM",), number=7):
    pull = copy.deepcopy(load_fixture("webhooks", "pull_request_label.json")["pull_request"])
    pull["number"] = number
    pull["labels"] = [
        {"id": i, "name": n, "color": "000000", "exclusive": False} for i, n in enumerate(labels)
    ]
    return project_pull(pull, [])


def ready_store():
    store = Store(FakeClock())
    store.mark_ready()
    return store


def test_revision_increments_by_one_per_event():
    store = ready_store()
    store.upsert(record(), 1, CAUSE)
    store.upsert(record(("x",)), 2, CAUSE)
    store.remove((record()["repo_id"], 7), 3, "closed", CAUSE)
    assert [e.revision for e in store.ring] == [1, 2, 3]
    assert store.revision == 3


def test_identical_upsert_emits_nothing():
    store = ready_store()
    store.upsert(record(), 1, CAUSE)
    assert not store.upsert(record(), 2, CAUSE)
    assert store.revision == 1


def test_stale_seq_dropped():
    store = ready_store()
    store.upsert(record(("new",)), 5, CAUSE)
    assert not store.upsert(record(("old",)), 4, CAUSE)
    assert store.get((record()["repo_id"], 7))["labels"][0]["name"] == "new"
    assert store.stale_observations == 1


def test_tombstone_blocks_older_listing_and_expires():
    store = ready_store()
    key = (record()["repo_id"], 7)
    store.upsert(record(), 1, CAUSE)
    store.remove(key, 10, "closed", CAUSE)
    assert not store.upsert(record(), 9, CAUSE)  # listing started before the close
    assert store.get(key) is None
    assert store.upsert(record(), 11, CAUSE)  # a newer observation reopens it


def test_tombstone_purged_after_ttl():
    clock = FakeClock()
    store = Store(clock)
    store.mark_ready()
    key = (record()["repo_id"], 7)
    store.remove(key, 10, "closed", CAUSE)
    clock._mono += 601
    store.purge_tombstones()
    assert store.upsert(record(), 5, CAUSE)


def test_changed_fields_exact():
    store = ready_store()
    store.upsert(record(), 1, CAUSE)
    store.upsert(record(("LGTM", "x")), 2, CAUSE)
    created, updated = store.ring
    assert created.data["change"] == "created"
    assert "labels" in created.data["changed_fields"] and "key" in created.data["changed_fields"]
    assert updated.data["change"] == "updated"
    assert updated.data["changed_fields"] == ["labels"]
    assert "body" not in updated.data["pull"]


def test_no_events_before_ready():
    store = Store(FakeClock())
    store.upsert(record(), 1, CAUSE)
    assert store.revision == 0 and not store.ring
    store.mark_ready()
    assert store.revision == 0
