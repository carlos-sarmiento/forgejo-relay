import re
import tomllib
from pathlib import Path

import forgejo_relay


def test_version_is_calendar_and_matches_package():
    root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads(root.joinpath("pyproject.toml").read_text())
    version = pyproject["project"]["version"]
    assert re.fullmatch(r"\d{4}\.\d{2}\.\d{2}(\.[1-9]\d*)?", version)

    # Installed metadata is PEP 440-normalized (2026.10.08 -> 2026.10.8).
    def parts(text):
        return tuple(int(x) for x in text.split("."))

    assert parts(forgejo_relay.__version__) == parts(version)
