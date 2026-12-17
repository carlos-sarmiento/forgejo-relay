import asyncio

import httpx
import pytest

from forgejo_relay.api import build_app
from tests.conftest import auth, fixture_body, make_config, settle, webhook_headers


@pytest.fixture
async def api(world, clock):
    app = build_app(make_config(), clock=clock, forgejo_transport=world.transport, start_sync=False)
    task = asyncio.create_task(app.state.syncer.run())
    for _ in range(200):
        await settle()
        if app.state.store.ready:
            break
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://relay")
    yield app, client
    task.cancel()
    await client.aclose()


async def test_auth(api):
    _, client = api
    assert (await client.get("/v1/pulls")).status_code == 401
    bad = await client.get("/v1/pulls", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401 and bad.headers["www-authenticate"] == "Bearer"
    assert (await client.get("/v1/pulls", headers=auth("dashboard"))).status_code == 200
    assert (await client.get("/v1/pulls", headers=auth("review-bot"))).status_code == 200
    health = await client.get("/healthz")
    assert health.status_code == 200 and health.json()["status"] == "ready"
    assert (await client.get("/v1/status", headers=auth())).json()["pulls"] == 5


async def test_webhook_ignores_bearer_and_needs_signature(api):
    _, client = api
    body = fixture_body("pull_request_label.json")
    no_sig = await client.post(
        "/webhooks/forgejo",
        content=body,
        headers={**auth(), "X-Forgejo-Event-Type": "pull_request_label"},
    )
    assert no_sig.status_code == 401
    ok = await client.post(
        "/webhooks/forgejo", content=body, headers=webhook_headers("pull_request_label", body)
    )
    assert ok.status_code == 202 and ok.json() == {"status": "accepted"}


async def test_snapshot_shape_and_filters(api):
    _, client = api
    snap = (await client.get("/v1/pulls", headers=auth())).json()
    assert set(snap) == {"epoch", "revision", "synced_at", "last_webhook_at", "stale", "pulls"}
    assert snap["revision"] == 0 and snap["stale"] is False and snap["synced_at"].endswith("Z")
    assert [p["key"] for p in snap["pulls"]] == [
        "Globex/service-config#73",
        "Initech/appPortal#11",
        "Initech/infra#229",
        "Initech/infra#230",
        "Initech/infra#252",
    ]
    assert all("body" not in p for p in snap["pulls"])

    async def keys(query):
        response = await client.get("/v1/pulls" + query, headers=auth())
        assert response.status_code == 200, response.text
        return [p["key"] for p in response.json()["pulls"]]

    assert await keys("?owner=globex") == ["Globex/service-config#73"]
    assert len(await keys("?owner=Globex&owner=initech")) == 5
    assert await keys("?repo=initech/APPPORTAL") == ["Initech/appPortal#11"]
    assert len(await keys("?label=LGTM")) == 3
    assert await keys("?label=LGTM&label=missing") == []
    assert len(await keys("?draft=false&state=open")) == 5
    body = (await client.get("/v1/pulls?include=body", headers=auth())).json()
    assert all("body" in p for p in body["pulls"])
    for query, param in [
        ("?bogus=1", "bogus"),
        ("?state=closed", "state"),
        ("?draft=yes", "draft"),
        ("?include=all", "include"),
    ]:
        response = await client.get("/v1/pulls" + query, headers=auth())
        assert response.status_code == 400 and response.json()["parameter"] == param


async def test_single_pull(api):
    _, client = api
    found = await client.get("/v1/pulls/initech/INFRA/229", headers=auth())
    assert found.status_code == 200 and "body" in found.json()["pull"]
    missing = await client.get("/v1/pulls/Initech/infra/9999", headers=auth())
    assert missing.status_code == 404 and missing.json() == {"error": "not_found"}


async def test_not_ready_503(world, clock):
    world.fail(r"/repos/issues/search", 500)
    app = build_app(make_config(), clock=clock, forgejo_transport=world.transport, start_sync=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://relay"
    ) as client:
        assert (await client.get("/v1/pulls", headers=auth())).json() == {"error": "not_ready"}
        assert (await client.get("/v1/events", headers=auth())).status_code == 503
        assert (await client.get("/healthz")).json()["status"] == "starting"
