import pytest

from forgejo_relay.store import RING_SIZE, Store
from tests.conftest import FakeClock


def store_with(n):
    store = Store(FakeClock())
    store.mark_ready()
    for _ in range(n):
        store.emit("resync.completed", {})
    return store


def test_live_without_header():
    assert store_with(3).replay_decision(None) == ("live", [])


def test_equal_is_live():
    store = store_with(3)
    assert store.replay_decision(f"{store.epoch}:3")[0] == "live"


def test_replay_from_middle_and_from_zero():
    store = store_with(3)
    outcome, events = store.replay_decision(f"{store.epoch}:1")
    assert outcome == "replay" and [e.revision for e in events] == [2, 3]
    outcome, events = store.replay_decision(f"{store.epoch}:0")
    assert outcome == "replay" and [e.revision for e in events] == [1, 2, 3]


def test_ring_boundaries():
    store = store_with(RING_SIZE + 10)
    r_min = store.ring[0].revision
    assert r_min == 11
    assert store.replay_decision(f"{store.epoch}:{r_min - 1}")[0] == "replay"
    assert store.replay_decision(f"{store.epoch}:{r_min - 2}")[0] == "not_replayable"
    assert store.replay_decision(f"{store.epoch}:{store.revision + 1}")[0] == "not_replayable"


def test_empty_ring():
    store = store_with(0)
    assert store.replay_decision(f"{store.epoch}:0")[0] == "live"
    assert store.replay_decision(f"{store.epoch}:1")[0] == "not_replayable"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "abc",
        "zzzzzzzzzzzzzzzz:1",
        "0123456789abcdef:01",
        "0123456789abcdef:-1",
        "0123456789ABCDEF:1",
    ],
)
def test_invalid_ids(value):
    assert store_with(1).replay_decision(value)[0] == "invalid_last_event_id"


def test_epoch_mismatch():
    store = store_with(1)
    other = "0" * 16 if store.epoch != "0" * 16 else "1" * 16
    assert store.replay_decision(f"{other}:1")[0] == "epoch_mismatch"
