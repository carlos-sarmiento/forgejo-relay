import copy

import pytest

from forgejo_relay.model import RECORD_FIELDS, normalize_time, project_pull, public_view
from tests.fakes.fake_forgejo import load_fixture

REVIEW = load_fixture("api", "review.template.json")


def harvested_pull():
    # A real PullRequest object as Forgejo serialized it (webhook payload).
    return copy.deepcopy(load_fixture("webhooks", "pull_request_label.json")["pull_request"])


def test_projection_of_harvested_pull():
    pull = harvested_pull()
    record = project_pull(pull, [REVIEW, {**REVIEW, "id": 0, "state": "PENDING"}])
    assert list(record) == list(RECORD_FIELDS)
    assert record["owner"] == pull["base"]["repo"]["owner"]["login"]
    assert record["repo"] == pull["base"]["repo"]["name"]
    assert record["repo_id"] == pull["base"]["repo"]["id"]
    assert record["key"] == f"{record['owner']}/{record['repo']}#{pull['number']}"
    assert record["head_sha"] == pull["head"]["sha"]
    assert record["head_branch"] == pull["head"]["label"]
    assert record["base_branch"] == pull["base"]["ref"]
    assert record["author"] == pull["user"]["login"]
    assert "email" not in record["author_profile"]
    assert record["labels"] == sorted(
        [
            {"id": x["id"], "name": x["name"], "color": x["color"], "exclusive": x["exclusive"]}
            for x in pull["labels"]
        ],
        key=lambda x: (x["name"], x["id"]),
    )
    assert [r["state"] for r in record["reviews"]] == ["COMMENT"]  # PENDING dropped
    assert record["reviews"][0]["submitted_at"] == "2026-10-08T02:12:49Z"
    assert record["state"] == "open"
    assert record["updated_at"].endswith("Z")
    assert "body" not in public_view(record, include_body=False)
    assert public_view(record, include_body=True)["body"] == pull["body"]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-10-07T21:12:49-05:00", "2026-10-08T02:12:49Z"),
        ("2026-10-08T02:12:49+00:00", "2026-10-08T02:12:49Z"),
        ("2026-10-08T02:12:49Z", "2026-10-08T02:12:49Z"),
        (None, None),
    ],
)
def test_normalize_time(raw, expected):
    assert normalize_time(raw) == expected


def test_label_sort_and_empty_shas():
    pull = harvested_pull()
    pull["labels"] = [
        {"id": 9, "name": "b", "color": "000000", "exclusive": False},
        {"id": 3, "name": "a", "color": "ffffff", "exclusive": True},
        {"id": 1, "name": "b", "color": "000000", "exclusive": False},
    ]
    pull["head"]["sha"] = ""
    pull["merge_base"] = ""
    pull["assignees"] = None
    record = project_pull(pull, [])
    assert [(x["name"], x["id"]) for x in record["labels"]] == [("a", 3), ("b", 1), ("b", 9)]
    assert record["head_sha"] is None and record["merge_base"] is None
    assert record["assignees"] == []


def test_repo_flags():
    pull = harvested_pull()
    pull["base"]["repo"]["mirror"] = True
    pull["base"]["repo"]["has_pull_requests"] = False
    record = project_pull(pull, [])
    assert record["repo_mirror"] is True and record["repo_has_pull_requests"] is False
