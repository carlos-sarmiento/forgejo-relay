"""Consumer bearer-token check against configured SHA-256 hashes."""

from __future__ import annotations

import hashlib
import hmac


class BearerAuth:
    def __init__(self, consumers: dict[str, str]) -> None:
        # label -> sha256 hex of the token
        self._consumers = dict(consumers)

    def identify(self, authorization: str | None) -> str | None:
        """Return the consumer label for a valid ``Bearer`` header, else None."""
        if not authorization:
            return None
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        digest = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()
        match = None
        for label, expected in self._consumers.items():
            if hmac.compare_digest(digest, expected):
                match = label
        return match
