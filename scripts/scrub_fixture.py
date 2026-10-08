"""Scrub a harvested Forgejo JSON document before it is committed as a fixture.

Usage: python scripts/scrub_fixture.py < raw.json > scrubbed.json

Rules: every ``email`` becomes ``redacted@example.invalid``;
every string ``body``/``content``/``from``/``message`` becomes
``fixture body`` (``from`` holds previous titles/bodies, ``message`` commit text); a user object's
``full_name`` (a mapping that also has ``login``) becomes ``""``. Everything
else is kept unchanged.
"""

from __future__ import annotations

import json
import sys
from typing import Any

REDACTED_EMAIL = "redacted@example.invalid"


def scrub(value: Any) -> Any:
    if isinstance(value, list):
        return [scrub(item) for item in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    is_user = "login" in value
    for key, item in value.items():
        if key == "email":
            out[key] = REDACTED_EMAIL
        elif key in ("body", "content", "from", "message") and isinstance(item, str):
            out[key] = "fixture body"
        elif key == "full_name" and is_user and isinstance(item, str):
            out[key] = ""
        else:
            out[key] = scrub(item)
    return out


def main() -> None:
    document = json.load(sys.stdin)
    json.dump(scrub(document), sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
