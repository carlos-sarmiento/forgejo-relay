"""Projection of Forgejo pull requests into relay records."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

# Field order of a record. ``body`` is stored but serialized only on request.
RECORD_FIELDS = (
    "key",
    "owner",
    "repo",
    "repo_full_name",
    "repo_id",
    "repo_mirror",
    "repo_has_pull_requests",
    "number",
    "id",
    "state",
    "title",
    "html_url",
    "draft",
    "author",
    "author_profile",
    "labels",
    "assignees",
    "requested_reviewers",
    "requested_reviewer_teams",
    "reviews",
    "head_branch",
    "head_sha",
    "head_repo_full_name",
    "base_branch",
    "base_sha",
    "merge_base",
    "mergeable",
    "created_at",
    "updated_at",
    "ci",
    "body",
)

# Forgejo Actions run statuses that are final (models/actions/status.go IsDone).
CI_DONE = frozenset({"success", "failure", "cancelled", "skipped"})
CI_FAILED = frozenset({"failure", "cancelled"})


class ProjectionError(ValueError):
    """The Forgejo object lacks a field the record requires."""


def normalize_time(value: str | None) -> str | None:
    if value is None:
        return None
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _none_if_empty(value: str | None) -> str | None:
    return value if value else None


def _user_ref(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    return {"id": user.get("id"), "login": user.get("login")}


def _profile(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    return {
        "id": user.get("id"),
        "login": user.get("login"),
        "full_name": user.get("full_name"),
        "avatar_url": user.get("avatar_url"),
        "html_url": user.get("html_url"),
    }


def _fold(value: Any) -> str:
    return str(value or "").casefold()


def project_reviews(reviews: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for review in reviews:
        if review is None or review.get("state") == "PENDING":
            continue
        team = review.get("team")
        out.append(
            {
                "id": review.get("id"),
                "user": _user_ref(review.get("user")),
                "team": {"id": team.get("id"), "name": team.get("name")} if team else None,
                "state": review.get("state"),
                "commit_id": _none_if_empty(review.get("commit_id")),
                "submitted_at": normalize_time(review.get("submitted_at")),
                "stale": review.get("stale") is True,
                "dismissed": review.get("dismissed") is True,
                "official": review.get("official") is True,
            }
        )
    out.sort(key=lambda item: item["id"] or 0)
    return out


def summarize_runs(runs: list[dict[str, Any]], head_sha: str | None) -> dict[str, Any] | None:
    """Summarize the latest Actions run of each workflow on the head commit.

    Returns None when there is no head commit or no run for it. Otherwise
    `state` is `pending` while any latest run is not done, else `failure`
    when any failed or was cancelled, else `success`; `finished_at` is the
    latest stop time once every run is done (else null). `failed` counts the
    latest runs that failed or were cancelled, even while others still run.
    """
    if not head_sha:
        return None
    latest: dict[str, dict[str, Any]] = {}
    for run in runs:
        if not isinstance(run, dict) or run.get("commit_sha") != head_sha:
            continue
        workflow = str(run.get("workflow_id") or "")
        held = latest.get(workflow)
        if held is None or (run.get("id") or 0) > (held.get("id") or 0):
            latest[workflow] = run
    if not latest:
        return None
    statuses = [str(run.get("status") or "") for run in latest.values()]
    failed = sum(status in CI_FAILED for status in statuses)
    if any(status not in CI_DONE for status in statuses):
        return {"state": "pending", "finished_at": None, "runs": len(latest), "failed": failed}
    stops = []
    for run in latest.values():
        try:
            stopped = normalize_time(run.get("stopped"))
        except (TypeError, ValueError):
            stopped = None
        if stopped is not None and not stopped.startswith(("0001-", "1970-")):
            stops.append(stopped)
    return {
        "state": "failure" if failed else "success",
        "finished_at": max(stops) if stops else None,
        "runs": len(latest),
        "failed": failed,
    }


def project_pull(
    pull: dict[str, Any], reviews: list[dict[str, Any]], ci: dict[str, Any] | None = None
) -> dict[str, Any]:
    try:
        base = pull["base"]
        base_repo = base["repo"]
        owner = base_repo["owner"]["login"]
        repo = base_repo["name"]
        number = int(pull["number"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ProjectionError(f"pull request lacks {exc}") from None
    head = pull.get("head") or {}
    head_repo = head.get("repo")
    repo_id = base_repo.get("id")
    if repo_id is None:
        repo_id = base.get("repo_id")
    labels = [
        {
            "id": label.get("id"),
            "name": label.get("name"),
            "color": label.get("color"),
            "exclusive": label.get("exclusive") is True,
        }
        for label in (pull.get("labels") or [])
        if label
    ]
    labels.sort(key=lambda item: (item["name"] or "", item["id"] or 0))
    assignees = [_user_ref(user) for user in (pull.get("assignees") or []) if user]
    assignees.sort(key=lambda item: _fold(item["login"]))
    reviewers = [_user_ref(user) for user in (pull.get("requested_reviewers") or []) if user]
    reviewers.sort(key=lambda item: _fold(item["login"]))
    teams = [
        {"id": team.get("id"), "name": team.get("name")}
        for team in (pull.get("requested_reviewers_teams") or [])
        if team
    ]
    teams.sort(key=lambda item: _fold(item["name"]))
    user = pull.get("user")
    record = {
        "key": f"{owner}/{repo}#{number}",
        "owner": owner,
        "repo": repo,
        "repo_full_name": base_repo.get("full_name") or f"{owner}/{repo}",
        "repo_id": int(repo_id),
        "repo_mirror": base_repo.get("mirror") is True,
        "repo_has_pull_requests": base_repo.get("has_pull_requests") is True,
        "number": number,
        "id": pull.get("id"),
        "state": "open",
        "title": pull.get("title") or "",
        "html_url": pull.get("html_url"),
        "draft": pull.get("draft") is True,
        "author": user.get("login") if user else None,
        "author_profile": _profile(user),
        "labels": labels,
        "assignees": assignees,
        "requested_reviewers": reviewers,
        "requested_reviewer_teams": teams,
        "reviews": project_reviews(reviews),
        "head_branch": head.get("label"),
        "head_sha": _none_if_empty(head.get("sha")),
        "head_repo_full_name": head_repo.get("full_name") if head_repo else None,
        "base_branch": base.get("ref"),
        "base_sha": _none_if_empty(base.get("sha")),
        "merge_base": _none_if_empty(pull.get("merge_base")),
        "mergeable": pull.get("mergeable") is True,
        "created_at": normalize_time(pull.get("created_at")),
        "updated_at": normalize_time(pull.get("updated_at")),
        "ci": ci,
        "body": pull.get("body") or "",
    }
    return record


def public_view(record: dict[str, Any], include_body: bool) -> dict[str, Any]:
    if include_body:
        return dict(record)
    return {key: value for key, value in record.items() if key != "body"}


def changed_fields(old: dict[str, Any] | None, new: dict[str, Any]) -> list[str]:
    if old is None:
        return sorted(RECORD_FIELDS)
    return sorted(key for key in RECORD_FIELDS if old.get(key) != new.get(key))
