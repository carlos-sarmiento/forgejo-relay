"""Forgejo webhook verification and routing.

Webhooks are invalidations only: they mark PRs dirty for the refresh worker.
The handler never calls Forgejo (Forgejo gives up on a delivery after 5 s).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections import OrderedDict
from typing import Any

from .sync import FOLLOWUP_DELAY_S, REFRESH_DEBOUNCE_S, Syncer

MAX_BODY_BYTES = 5 * 1024 * 1024
DELIVERY_LRU = 1024

# Event type -> where the PR number lives. Exhaustive; see the push and
# repository branches in route().
PULL_EVENTS: dict[str, tuple[str, ...]] = {
    "pull_request": ("number",),
    "pull_request_assign": ("number",),
    "pull_request_label": ("number",),
    "pull_request_milestone": ("number",),
    "pull_request_comment": ("issue", "number"),
    "pull_request_review_approved": ("number",),
    "pull_request_review_rejected": ("number",),
    "pull_request_review_comment": ("number",),
    "pull_request_review_request": ("number",),
    "pull_request_sync": ("number",),
}
# Forgejo Actions run completion (Forgejo 16 services/webhook/notifier.go
# ActionRunNowDone). The repository sits in run.repository, not top level.
ACTION_RUN_EVENTS = frozenset({"action_run_success", "action_run_failure", "action_run_recover"})
ROUTED_EVENTS = frozenset(PULL_EVENTS) | {"push", "repository"} | ACTION_RUN_EVENTS


class WebhookRejected(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status = status
        self.error = error


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not header:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.strip().lower())


class WebhookProcessor:
    def __init__(self, secret: str, syncer: Syncer) -> None:
        self.secret = secret
        self.syncer = syncer
        self._seen: OrderedDict[str, None] = OrderedDict()

    def _first(self, headers: Any, *names: str) -> str | None:
        for name in names:
            value = headers.get(name)
            if value:
                return value
        return None

    def handle(self, headers: Any, body: bytes) -> str:
        """Process one delivery. Returns 'accepted', 'ignored' or 'duplicate'.

        Raises WebhookRejected for 401/400 outcomes.
        """
        counters = self.syncer.state.counters
        signature = self._first(headers, "X-Forgejo-Signature", "X-Gitea-Signature")
        if not verify_signature(self.secret, body, signature):
            counters.webhooks_rejected_signature += 1
            raise WebhookRejected(401, "invalid_signature")
        event_type = self._first(headers, "X-Forgejo-Event-Type", "X-Gitea-Event-Type")
        if not event_type:
            counters.webhooks_rejected_other += 1
            raise WebhookRejected(400, "missing_event_type")
        delivery = self._first(headers, "X-Forgejo-Delivery", "X-Gitea-Delivery")
        if delivery is not None:
            if delivery in self._seen:
                counters.duplicate_deliveries += 1
                return "duplicate"
            self._seen[delivery] = None
            while len(self._seen) > DELIVERY_LRU:
                self._seen.popitem(last=False)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            payload = None
        if not isinstance(payload, dict):
            counters.webhooks_rejected_other += 1
            raise WebhookRejected(400, "malformed_payload")
        if event_type not in ROUTED_EVENTS:
            counters.webhooks_ignored += 1
            return "ignored"
        try:
            outcome = self.route(event_type, delivery, payload)
        except (KeyError, TypeError, ValueError):
            counters.webhooks_rejected_other += 1
            raise WebhookRejected(400, "malformed_payload") from None
        if outcome == "ignored":
            counters.webhooks_ignored += 1
        else:
            counters.webhooks_accepted += 1
            self.syncer.state.last_webhook_at = self.syncer.clock.now_utc()
        return outcome

    def route(self, event_type: str, delivery: str | None, payload: dict[str, Any]) -> str:
        if event_type in ACTION_RUN_EVENTS:
            return self.route_action_run(event_type, delivery, payload)
        repository = payload["repository"]
        owner = repository["owner"]["login"]
        repo_id = int(repository["id"])
        full_name = str(repository["full_name"])
        if not self.syncer.owner_allowed(owner):
            return "ignored"
        cause = {"source": "webhook", "event_type": event_type, "delivery": delivery}
        if event_type in PULL_EVENTS:
            if event_type == "pull_request_comment" and payload.get("is_pull") is not True:
                return "ignored"
            value: Any = payload
            for part in PULL_EVENTS[event_type]:
                value = value[part]
            key = (repo_id, int(value))
            self.syncer.refresh(key, REFRESH_DEBOUNCE_S, full_name, cause)
            if event_type == "pull_request_sync":
                self.syncer.followup(key, FOLLOWUP_DELAY_S, full_name, cause)
            return "accepted"
        if event_type == "push":
            ref = payload["ref"]
            if not isinstance(ref, str):
                raise ValueError("ref")
            if ref.startswith("refs/heads/"):
                branch = ref[len("refs/heads/") :]
                for record in self.syncer.store.records_of_repo(repo_id):
                    if record["base_branch"] == branch:
                        key = (repo_id, record["number"])
                        self.syncer.followup(key, FOLLOWUP_DELAY_S, full_name, cause)
            return "accepted"
        # repository
        if payload["action"] == "deleted":
            self.syncer.remove_repo(repo_id, cause)
        return "accepted"

    def route_action_run(
        self, event_type: str, delivery: str | None, payload: dict[str, Any]
    ) -> str:
        run = payload["run"]
        repository = run["repository"]
        owner = repository["owner"]["login"]
        repo_id = int(repository["id"])
        full_name = str(repository["full_name"])
        commit_sha = run["commit_sha"]
        if not isinstance(commit_sha, str) or not commit_sha:
            raise ValueError("commit_sha")
        if not self.syncer.owner_allowed(owner):
            return "ignored"
        cause = {"source": "webhook", "event_type": event_type, "delivery": delivery}
        if self.syncer.refresh_head(repo_id, commit_sha, full_name, cause) == 0:
            return "ignored"
        return "accepted"
