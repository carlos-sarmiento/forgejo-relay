import re
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def test_fixtures_are_scrubbed():
    for path in FIXTURES.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        for match in EMAIL.findall(text):
            # Only the redaction marker and git SSH URLs (git@host) may remain.
            assert match == "redacted@example.invalid" or match.startswith("git@"), (path, match)
