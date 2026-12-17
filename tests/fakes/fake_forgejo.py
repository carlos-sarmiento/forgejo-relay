"""In-memory fake of the five Forgejo endpoints the relay calls.

PR objects are built from synthetic payloads in Forgejo's JSON format (tests/fixtures), so their
shape is Forgejo's, not invented. Served through ``httpx.MockTransport``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
MAX_LIMIT = 50
DEFAULT_LIMIT = 30


def load_fixture(*parts: str) -> Any:
    return json.loads(FIXTURES.joinpath(*parts).read_text(encoding="utf-8"))


def _template_pull() -> dict[str, Any]:
    return load_fixture("webhooks", "pull_request_sync.json")["pull_request"]


def _template_review() -> dict[str, Any]:
    return load_fixture("api", "review.template.json")


@dataclass
class Repo:
    id: int
    owner: str
    name: str
    mirror: bool = False

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass
class Failure:
    pattern: re.Pattern[str]
    status: int
    times: int


@dataclass
class FakeForgejo:
    user_login: str = "ci-bot"
    repos: dict[int, Repo] = field(default_factory=dict)
    pulls: dict[tuple[int, int], dict[str, Any]] = field(default_factory=dict)
    reviews: dict[tuple[int, int], list[dict[str, Any]]] = field(default_factory=dict)
    # Actions runs per repo id, newest last; a repo id absent here answers 404
    # on actions/runs (Actions disabled).
    runs: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    request_log: list[str] = field(default_factory=list)
    in_flight: int = 0
    in_flight_max: int = 0
    failures: list[Failure] = field(default_factory=list)
    null_entries: set[int] = field(default_factory=set)  # repo ids whose listing has a null
    hold: asyncio.Event | None = None  # when set, requests wait for it

    # ----- world building -----------------------------------------------------

    def add_repo(self, repo_id: int, owner: str, name: str, mirror: bool = False) -> Repo:
        repo = Repo(repo_id, owner, name, mirror)
        self.repos[repo_id] = repo
        return repo

    def add_pull(
        self,
        repo_id: int,
        number: int,
        *,
        title: str | None = None,
        labels: list[str] = (),
        head_sha: str = "a" * 40,
        base_branch: str = "main",
        state: str = "open",
        merged: bool = False,
        reviews: int = 0,
    ) -> dict[str, Any]:
        repo = self.repos[repo_id]
        pull = copy.deepcopy(_template_pull())
        pull["number"] = number
        pull["id"] = repo_id * 10_000 + number
        pull["title"] = title or f"Fixture PR {number}"
        pull["state"] = state
        pull["merged"] = merged
        pull["html_url"] = f"https://forgejo.example.com/{repo.full_name}/pulls/{number}"
        pull["labels"] = [
            {"id": 1000 + i, "name": name, "color": "2da44e", "exclusive": False}
            for i, name in enumerate(labels)
        ]
        pull["head"]["sha"] = head_sha
        pull["base"]["ref"] = base_branch
        pull["base"]["label"] = base_branch
        base_repo = pull["base"]["repo"]
        base_repo.update(
            id=repo_id,
            name=repo.name,
            full_name=repo.full_name,
            mirror=repo.mirror,
            has_pull_requests=True,
        )
        base_repo["owner"] = {**base_repo["owner"], "login": repo.owner}
        pull["base"]["repo_id"] = repo_id
        self.pulls[(repo_id, number)] = pull
        review = _template_review()
        self.reviews[(repo_id, number)] = [
            {**copy.deepcopy(review), "id": repo_id * 1000 + number * 10 + i}
            for i in range(reviews)
        ]
        return pull

    def add_run(
        self,
        repo_id: int,
        commit_sha: str,
        *,
        workflow_id: str = "check.yml",
        status: str = "running",
        stopped: str = "0001-01-01T00:00:00Z",
    ) -> dict[str, Any]:
        runs = self.runs.setdefault(repo_id, [])
        run = {
            "id": 50_000 + sum(len(items) for items in self.runs.values()),
            "workflow_id": workflow_id,
            "commit_sha": commit_sha,
            "status": status,
            "started": "2026-11-26T18:00:00Z",
            "stopped": stopped,
        }
        runs.append(run)
        return run

    def set_labels(self, repo_id: int, number: int, labels: list[str]) -> None:
        self.pulls[(repo_id, number)]["labels"] = [
            {"id": 1000 + i, "name": name, "color": "2da44e", "exclusive": False}
            for i, name in enumerate(labels)
        ]

    def close_pull(self, repo_id: int, number: int, merged: bool = False) -> None:
        pull = self.pulls[(repo_id, number)]
        pull["state"] = "closed"
        pull["merged"] = merged

    def fail(self, pattern: str, status: int, times: int = 1_000_000) -> None:
        self.failures.append(Failure(re.compile(pattern), status, times))

    def count(self, pattern: str) -> int:
        regex = re.compile(pattern)
        return sum(1 for entry in self.request_log if regex.search(entry))

    # ----- serving ----------------------------------------------------------------

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        self.in_flight += 1
        self.in_flight_max = max(self.in_flight_max, self.in_flight)
        try:
            await asyncio.sleep(0)
            if self.hold is not None:
                await self.hold.wait()
            entry = f"{request.method} {request.url.path}?{request.url.query.decode()}"
            self.request_log.append(entry)
            for failure in self.failures:
                if failure.times > 0 and failure.pattern.search(entry):
                    failure.times -= 1
                    return httpx.Response(failure.status, json={"message": "injected"})
            return self._route(request)
        finally:
            self.in_flight -= 1

    def _paged(self, request: httpx.Request, items: list[Any]) -> httpx.Response:
        params = request.url.params
        limit = min(int(params.get("limit", DEFAULT_LIMIT)), MAX_LIMIT)
        page = int(params.get("page", 1))
        chunk = items[(page - 1) * limit : page * limit]
        return httpx.Response(200, json=chunk, headers={"X-Total-Count": str(len(items))})

    def _repo_by_name(self, owner: str, name: str) -> Repo | None:
        for repo in self.repos.values():
            if (
                repo.owner.casefold() == owner.casefold()
                and repo.name.casefold() == name.casefold()
            ):
                return repo
        return None

    def _route(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        assert path.startswith("/api/v1/"), path
        path = path[len("/api/v1") :]
        if path == "/user":
            return httpx.Response(200, json={"id": 1, "login": self.user_login})
        if path == "/repos/issues/search":
            items = []
            for (repo_id, number), pull in sorted(self.pulls.items()):
                if pull["state"] != "open":
                    continue
                repo = self.repos[repo_id]
                items.append(
                    {
                        "number": number,
                        "state": "open",
                        "repository": {
                            "id": repo_id,
                            "name": repo.name,
                            "owner": repo.owner,
                            "full_name": repo.full_name,
                        },
                        "pull_request": {"draft": False, "merged": False},
                    }
                )
            return self._paged(request, items)
        runs_match = re.fullmatch(r"/repos/([^/]+)/([^/]+)/actions/runs", path)
        if runs_match:
            runs_repo = self._repo_by_name(runs_match.group(1), runs_match.group(2))
            if runs_repo is None or runs_repo.id not in self.runs:
                return httpx.Response(404, json={"message": "not found"})
            sha = request.url.params.get("head_sha")
            limit = min(int(request.url.params.get("limit", DEFAULT_LIMIT)), MAX_LIMIT)
            matching = [
                run
                for run in reversed(self.runs[runs_repo.id])
                if not sha or run["commit_sha"] == sha
            ]
            return httpx.Response(
                200, json={"workflow_runs": matching[:limit], "total_count": len(matching)}
            )
        match = re.fullmatch(r"/repos/([^/]+)/([^/]+)/pulls(?:/(\d+)(/reviews)?)?", path)
        if not match:
            return httpx.Response(404, json={"message": "not found"})
        repo = self._repo_by_name(match.group(1), match.group(2))
        if repo is None:
            return httpx.Response(404, json={"message": "not found"})
        if match.group(3) is None:
            items: list[Any] = [
                pull
                for (repo_id, _), pull in sorted(self.pulls.items())
                if repo_id == repo.id and pull["state"] == "open"
            ]
            if repo.id in self.null_entries:
                items.append(None)
            return self._paged(request, items)
        key = (repo.id, int(match.group(3)))
        if key not in self.pulls:
            return httpx.Response(404, json={"message": "not found"})
        if match.group(4):
            return self._paged(request, self.reviews.get(key, []))
        return httpx.Response(200, json=self.pulls[key])
