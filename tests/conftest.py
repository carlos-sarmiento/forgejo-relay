from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from forgejo_relay.config import RelayConfig
from tests.fakes.fake_forgejo import FakeForgejo, load_fixture

WEBHOOK_SECRET = "test-webhook-secret-0123456789abcdef"
TOKENS = {"dashboard": "token-dashboard", "review-bot": "token-review-bot"}
FIXTURES = Path(__file__).resolve().parent / "fixtures"


class FakeClock:
    """Manual clock: sleep() blocks until advance() passes its wake time."""

    def __init__(self) -> None:
        self._mono = 1000.0
        self._utc = datetime(2026, 10, 8, 17, 0, 0, tzinfo=UTC)
        self._sleepers: list[tuple[float, asyncio.Future[None]]] = []

    def monotonic(self) -> float:
        return self._mono

    def now_utc(self) -> datetime:
        return self._utc

    async def sleep(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._sleepers.append((self._mono + seconds, future))
        await future

    async def advance(self, seconds: float) -> None:
        target = self._mono + seconds
        while True:
            await settle()
            due = [s for s in self._sleepers if s[0] <= target and not s[1].done()]
            if not due:
                break
            wake = min(s[0] for s in due)
            self._utc += timedelta(seconds=wake - self._mono)
            self._mono = wake
            for entry in [s for s in self._sleepers if s[0] <= wake]:
                self._sleepers.remove(entry)
                if not entry[1].done():
                    entry[1].set_result(None)
        self._utc += timedelta(seconds=target - self._mono)
        self._mono = target
        await settle()


async def settle(rounds: int = 50) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


def make_config(**forgejo: Any) -> RelayConfig:
    return RelayConfig.model_validate(
        {
            "schema_version": 1,
            "forgejo": {
                "api_base_url": "http://forgejo.test",
                "expected_username": "ci-bot",
                "allowed_owners": ["Initech", "Globex", "ci-bot"],
                "token": "relay-read-token",
                **forgejo,
            },
            "webhook": {"secret": WEBHOOK_SECRET},
            "consumers": {
                label: {"token_sha256": "sha256:" + hashlib.sha256(token.encode()).hexdigest()}
                for label, token in TOKENS.items()
            },
        }
    )


def sign(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def webhook_headers(event_type: str, body: bytes, delivery: str | None = None) -> dict[str, str]:
    headers = {"X-Forgejo-Event-Type": event_type, "X-Forgejo-Signature": sign(body)}
    if delivery:
        headers["X-Forgejo-Delivery"] = delivery
    return headers


def fixture_body(name: str, **overrides: Any) -> bytes:
    """Raw fixture bytes (indented JSON as Forgejo sends it), optionally patched."""
    raw = (FIXTURES / "webhooks" / name).read_bytes()
    if not overrides:
        return raw
    payload = json.loads(raw)
    for dotted, value in overrides.items():
        target = payload
        parts = dotted.split(".")
        for part in parts[:-1]:
            target = target[part]
        target[parts[-1]] = value
    return json.dumps(payload, indent=2).encode()


def auth(label: str = "dashboard") -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[label]}"}


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def world() -> FakeForgejo:
    """Fixture world mirroring the real shape on 2026-10-08 (owners, multi-PR repos)."""
    fake = FakeForgejo()
    fake.add_repo(4, "Initech", "infra")
    fake.add_repo(127, "Globex", "service-config")
    fake.add_repo(50, "Initech", "appPortal")
    fake.add_repo(900, "forkful", "other")  # owner outside the allowlist
    fake.add_pull(4, 229, labels=["LGTM"], reviews=1)
    fake.add_pull(4, 230, labels=["LGTM"], reviews=2)
    fake.add_pull(4, 252, labels=["Needs changes"])
    fake.add_pull(127, 51, labels=["LGTM"], base_branch="main", reviews=1)
    fake.add_pull(50, 11, labels=["Needs changes"])
    fake.add_pull(900, 1)
    return fake


__all__ = ["FakeClock", "load_fixture", "settle"]
