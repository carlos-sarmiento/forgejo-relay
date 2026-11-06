import hashlib

import pytest

from forgejo_relay.config import ConfigError, load_config

GOOD = """
schema_version: 1
forgejo:
  api_base_url: http://forgejo:3000/
  expected_username: ci-bot
  allowed_owners: [Initech, Globex, ci-bot]
  token: SECRETTOKENVALUE
webhook:
  secret: SECRETWEBHOOKVALUE-0123456789abcdef
consumers:
  dashboard:
    token_sha256: HASH
"""


def write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text.replace("HASH", "sha256:" + hashlib.sha256(b"t").hexdigest()))
    return path


def test_valid_config_loads_and_strips_trailing_slash(tmp_path):
    config = load_config(write(tmp_path, GOOD))
    assert config.forgejo.api_base_url == "http://forgejo:3000"
    assert config.forgejo.allowed_owners == ["Initech", "Globex", "ci-bot"]


@pytest.mark.parametrize(
    "old,new",
    [
        ("schema_version: 1", "schema_version: 2"),
        ("http://forgejo:3000/", "ftp://forgejo"),
        ("http://forgejo:3000/", "http://u:p@forgejo"),
        ("[Initech, Globex, ci-bot]", "[Initech, initech]"),
        ("[Initech, Globex, ci-bot]", "[]"),
        ("token: SECRETTOKENVALUE", "token: SECRET TOKENVALUE"),
        ("SECRETWEBHOOKVALUE-0123456789abcdef", "SECRETWEBHOOKVALUE-short"),
        ("  dashboard:", "  Dashboard:"),
        ("expected_username: ci-bot", "expected_username: ''"),
        ("consumers:\n  dashboard:\n    token_sha256: HASH", "consumers: {}"),
        ("webhook:", "unknown_key: 1\nwebhook:"),
    ],
)
def test_each_rule_rejects(tmp_path, old, new):
    assert old in GOOD
    with pytest.raises(ConfigError) as info:
        load_config(write(tmp_path, GOOD.replace(old, new)))
    message = str(info.value)
    assert "SECRETTOKENVALUE" not in message and "SECRETWEBHOOKVALUE" not in message


def test_bad_hash_rejected_without_echo(tmp_path):
    text = GOOD.replace("HASH", "NOTAHASH")
    path = tmp_path / "c.yaml"
    path.write_text(text)
    with pytest.raises(ConfigError) as info:
        load_config(path)
    assert "NOTAHASH" not in str(info.value)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "absent.yaml")


def test_bare_hex_digest_rejected(tmp_path):
    text = GOOD.replace("HASH", hashlib.sha256(b"t").hexdigest())
    path = tmp_path / "c.yaml"
    path.write_text(text)
    with pytest.raises(ConfigError):
        load_config(path)
