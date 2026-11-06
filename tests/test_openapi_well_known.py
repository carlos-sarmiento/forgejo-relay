"""The public OpenAPI document at ``/.well-known/openapi.json``."""

import httpx
import pytest
from fastapi.routing import APIRoute

from forgejo_relay.api import OPENAPI_PATH, build_app
from tests.conftest import TOKENS, WEBHOOK_SECRET, make_config


@pytest.fixture
async def client():
    app = build_app(make_config(), start_sync=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://relay") as c:
        yield app, c


async def test_get_serves_public_openapi_document(client):
    app, c = client
    response = await c.get(OPENAPI_PATH)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "public, max-age=300"
    document = response.json()
    assert document["openapi"].startswith("3.")
    assert document["info"]["title"] == "forgejo-relay"
    registered = {
        route.path
        for route in app.routes
        if isinstance(route, APIRoute) and route.include_in_schema
    }
    assert registered == set(document["paths"])
    assert {"/healthz", "/v1/status", "/v1/pulls", "/v1/events", "/webhooks/forgejo"} <= registered
    assert OPENAPI_PATH not in document["paths"]


async def test_head_is_public(client):
    _, c = client
    response = await c.head(OPENAPI_PATH)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.content == b""


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_other_methods_are_rejected(client, method):
    _, c = client
    assert (await c.request(method, OPENAPI_PATH)).status_code == 405


@pytest.mark.parametrize(
    "path", ["/docs", "/redoc", "/openapi.json", "/api/openapi.json", "/docs/oauth2-redirect"]
)
async def test_old_docs_routes_are_gone(client, path):
    _, c = client
    assert (await c.get(path)).status_code == 404


@pytest.mark.parametrize(
    "path", ["/.well-known/openapi.json/", "/.well-known/openapi.jsonx", "/.well-known/openapi"]
)
async def test_nearby_paths_are_not_served(client, path):
    _, c = client
    response = await c.get(path, follow_redirects=False)
    assert response.status_code != 200
    assert '"openapi"' not in response.text


async def test_document_contains_no_secrets(client):
    _, c = client
    body = (await c.get(OPENAPI_PATH)).text
    for secret in (WEBHOOK_SECRET, "relay-read-token", *TOKENS.values()):
        assert secret not in body
    assert '"example"' not in body


async def test_protected_api_still_requires_auth(client):
    _, c = client
    assert (await c.get("/v1/pulls")).status_code == 401
    assert (await c.get("/v1/status")).status_code == 401
