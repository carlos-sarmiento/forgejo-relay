"""Strictly serial Forgejo API client.

One request is in flight at a time, so the relay's single token never contends
with itself on Forgejo's ``access_token`` row.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from . import __version__
from .clock import Clock

log = logging.getLogger("forgejo_relay.forgejo")

PAGE_LIMIT = 50
SEARCH_PAGE_CAP = 40
PULLS_PAGE_CAP = 10
REVIEWS_PAGE_CAP = 4
RUNS_LIMIT = 50
RETRY_DELAYS = (2.0, 4.0, 8.0)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
REQUEST_TIMEOUT_S = 15.0


class ForgejoError(Exception):
    """A request failed after retries, or returned an unexpected status."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotFound(ForgejoError):
    """404, or any 3xx (renamed or moved repository)."""


class Unauthorized(ForgejoError):
    """401 or 403."""


class PaginationCapExceeded(ForgejoError):
    pass


@dataclass
class Page:
    items: list[Any]
    total: int | None


class ForgejoClient:
    def __init__(
        self,
        api_base_url: str,
        token: str,
        clock: Clock,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.clock = clock
        self._http = httpx.AsyncClient(
            base_url=api_base_url + "/api/v1",
            timeout=REQUEST_TIMEOUT_S,
            follow_redirects=False,
            transport=transport,
            headers={
                "Authorization": f"token {token}",
                "Accept": "application/json",
                "User-Agent": f"forgejo-relay/{__version__}",
            },
        )
        self._lock = asyncio.Semaphore(1)
        self.seq = 0
        self.requests = 0
        self.request_errors = 0

    async def close(self) -> None:
        await self._http.aclose()

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        attempt = 0
        while True:
            async with self._lock:
                self.requests += 1
                try:
                    response = await self._http.get(path, params=params)
                except httpx.TransportError as exc:
                    response = None
                    failure = f"transport error {type(exc).__name__}"
            if response is not None:
                status = response.status_code
                if 200 <= status < 300:
                    return response
                if 300 <= status < 400 or status == 404:
                    self.request_errors += 1
                    raise NotFound(f"GET {path} -> {status}", status)
                if status in (401, 403):
                    self.request_errors += 1
                    raise Unauthorized(f"GET {path} -> {status}", status)
                if status not in RETRY_STATUSES:
                    self.request_errors += 1
                    raise ForgejoError(f"GET {path} -> {status}", status)
                failure = f"status {status}"
            self.request_errors += 1
            if attempt >= len(RETRY_DELAYS):
                raise ForgejoError(f"GET {path} failed after retries: {failure}")
            log.warning("forgejo request retry path=%s reason=%s", path, failure)
            await self.clock.sleep(RETRY_DELAYS[attempt])
            attempt += 1

    async def _paged(
        self, path: str, params: dict[str, Any], cap: int, first_page_seq: bool = False
    ) -> tuple[list[Any], int | None, int | None]:
        """Return (items, X-Total-Count of page 1, seq) paging until a short page."""
        seq = self.next_seq() if first_page_seq else None
        items: list[Any] = []
        total: int | None = None
        for page in range(1, cap + 2):
            if page > cap:
                raise PaginationCapExceeded(f"GET {path} exceeded {cap} pages")
            response = await self._get(path, {**params, "limit": PAGE_LIMIT, "page": page})
            body = response.json()
            if not isinstance(body, list):
                raise ForgejoError(f"GET {path} returned a non-list body")
            if page == 1:
                header = response.headers.get("X-Total-Count")
                total = int(header) if header and header.isdigit() else None
            items.extend(body)
            if len(body) < PAGE_LIMIT:
                return items, total, seq
        raise AssertionError("unreachable")

    @staticmethod
    def _repo_path(full_name: str) -> str:
        owner, _, name = full_name.partition("/")
        return f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}"

    async def get_user(self) -> dict[str, Any]:
        return (await self._get("/user")).json()

    async def search_open_pulls(self) -> tuple[list[dict[str, Any]], int | None]:
        items, total, _ = await self._paged(
            "/repos/issues/search",
            {"type": "pulls", "state": "open", "sort": "oldest"},
            SEARCH_PAGE_CAP,
        )
        return items, total

    async def list_open_pulls(self, full_name: str) -> tuple[list[Any], int]:
        items, _, seq = await self._paged(
            self._repo_path(full_name) + "/pulls",
            {"state": "open", "sort": "oldest"},
            PULLS_PAGE_CAP,
            first_page_seq=True,
        )
        assert seq is not None
        return items, seq

    async def get_pull(self, full_name: str, number: int) -> tuple[dict[str, Any], int]:
        seq = self.next_seq()
        try:
            response = await self._get(f"{self._repo_path(full_name)}/pulls/{number}")
        except NotFound as exc:
            exc.seq = seq  # type: ignore[attr-defined]
            raise
        return response.json(), seq

    async def list_head_runs(self, full_name: str, head_sha: str) -> list[dict[str, Any]]:
        """Newest Actions runs (at most RUNS_LIMIT) for one commit, newest first."""
        response = await self._get(
            f"{self._repo_path(full_name)}/actions/runs",
            {"head_sha": head_sha, "limit": RUNS_LIMIT, "page": 1},
        )
        body = response.json()
        runs = body.get("workflow_runs") if isinstance(body, dict) else None
        if not isinstance(runs, list):
            raise ForgejoError(f"GET {full_name} actions/runs returned no workflow_runs list")
        return runs

    async def list_reviews(self, full_name: str, number: int) -> list[dict[str, Any]]:
        items, _, _ = await self._paged(
            f"{self._repo_path(full_name)}/pulls/{number}/reviews", {}, REVIEWS_PAGE_CAP
        )
        return items
