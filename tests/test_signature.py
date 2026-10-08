import hashlib
import hmac
import json

import pytest

from forgejo_relay.webhooks import WebhookRejected, verify_signature
from tests.conftest import WEBHOOK_SECRET, FakeClock, fixture_body, sign
from tests.helpers import build_relay


def test_valid_signature_over_raw_indented_bytes():
    body = fixture_body("pull_request_label.json")
    assert body.startswith(b"{\n  ")  # Forgejo sends indented JSON
    assert verify_signature(WEBHOOK_SECRET, body, sign(body))


def test_uppercase_hex_accepted():
    body = b"{}"
    assert verify_signature(WEBHOOK_SECRET, body, sign(body).upper())


@pytest.mark.parametrize(
    "mutate",
    [
        lambda body, sig: (body, None),
        lambda body, sig: (body, ""),
        lambda body, sig: (body, hmac.new(b"wrong", body, hashlib.sha256).hexdigest()),
        lambda body, sig: (body[:-2] + b"X" + body[-1:], sig),
        lambda body, sig: (json.dumps(json.loads(body)).encode(), sig),  # re-serialized
    ],
)
def test_rejections(mutate):
    body = fixture_body("pull_request_label.json")
    new_body, header = mutate(body, sign(body))
    assert not verify_signature(WEBHOOK_SECRET, new_body, header)


def _processor(world):
    return build_relay(world, FakeClock()).webhooks


def test_gitea_header_fallback(world):
    body = fixture_body("pull_request_label.json")
    headers = {"X-Gitea-Event-Type": "pull_request_label", "X-Gitea-Signature": sign(body)}
    assert _processor(world).handle(headers, body) == "accepted"


def test_sha1_hub_signature_alone_rejected(world):
    body = fixture_body("pull_request_label.json")
    sha1 = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha1).hexdigest()
    headers = {"X-Forgejo-Event-Type": "pull_request_label", "X-Hub-Signature": "sha1=" + sha1}
    with pytest.raises(WebhookRejected) as info:
        _processor(world).handle(headers, body)
    assert info.value.status == 401
