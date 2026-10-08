"""SSE end to end through a real uvicorn server on 127.0.0.1."""

import asyncio
import json
import socket

import httpx
import uvicorn

from forgejo_relay import api as api_module
from forgejo_relay.api import build_app
from tests.conftest import auth, fixture_body, make_config, webhook_headers


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    def __init__(self, world):
        self.app = build_app(make_config(), forgejo_transport=world.transport)
        self.port = free_port()
        self.server = uvicorn.Server(
            uvicorn.Config(
                self.app, host="127.0.0.1", port=self.port, log_level="warning", lifespan="on"
            )
        )
        self.url = f"http://127.0.0.1:{self.port}"

    async def __aenter__(self):
        self.task = asyncio.create_task(self.server.serve())
        for _ in range(500):
            await asyncio.sleep(0.01)
            if self.server.started and self.app.state.store.ready:
                return self
        raise AssertionError("server not ready")

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await self.task


async def read_events(response, count, timeout=10.0):
    """Collect `count` SSE items (events or comments) from a streaming response."""
    items, buffer = [], ""

    async def run():
        nonlocal buffer
        async for chunk in response.aiter_text():
            buffer += chunk
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                item = {}
                for line in block.split("\n"):
                    if line.startswith(":"):
                        item["comment"] = line[1:].strip()
                    elif line:
                        field, _, value = line.partition(": ")
                        item[field] = value
                if "data" in item:
                    item["data"] = json.loads(item["data"])
                if item and "retry" not in item:
                    items.append(item)
                if len(items) >= count:
                    return

    await asyncio.wait_for(run(), timeout)
    return items


async def label_webhook(client, url, number, delivery):
    body = fixture_body(
        "pull_request_label.json",
        number=number,
        **{
            "repository.id": 4,
            "repository.owner.login": "Initech",
            "repository.full_name": "Initech/infra",
        },
    )
    response = await client.post(
        url + "/webhooks/forgejo",
        content=body,
        headers=webhook_headers("pull_request_label", body, delivery),
    )
    assert response.status_code == 202


async def test_snapshot_then_stream_then_reconnect(world):
    async with Server(world) as srv, httpx.AsyncClient(timeout=20) as client:
        snap = (await client.get(srv.url + "/v1/pulls", headers=auth())).json()
        last = f"{snap['epoch']}:{snap['revision']}"
        async with client.stream(
            "GET", srv.url + "/v1/events", headers={**auth(), "Last-Event-ID": last}
        ) as stream:
            assert stream.headers["content-type"].startswith("text/event-stream")
            world.set_labels(4, 229, ["LGTM", "e2e"])
            await label_webhook(client, srv.url, 229, "a")
            (event,) = await read_events(stream, 1)
        assert event["event"] == "pull.upserted"
        assert event["id"] == f"{snap['epoch']}:1"
        assert event["data"]["pull"]["key"] == "Initech/infra#229"
        assert event["data"]["changed_fields"] == ["labels"]
        # A change while disconnected is replayed on reconnect.
        world.set_labels(4, 229, ["LGTM"])
        await label_webhook(client, srv.url, 229, "b")
        for _ in range(300):
            await asyncio.sleep(0.01)
            if srv.app.state.store.revision == 2:
                break
        async with client.stream(
            "GET", srv.url + "/v1/events", headers={**auth(), "Last-Event-ID": event["id"]}
        ) as stream:
            (replayed,) = await read_events(stream, 1)
        assert replayed["id"] == f"{snap['epoch']}:2"


async def test_restart_means_epoch_mismatch(world):
    async with Server(world) as first, httpx.AsyncClient(timeout=20) as client:
        old = (await client.get(first.url + "/v1/pulls", headers=auth())).json()
    async with Server(world) as second, httpx.AsyncClient(timeout=20) as client:
        headers = {**auth(), "Last-Event-ID": f"{old['epoch']}:{old['revision']}"}
        # A plain GET returns only because the server closes the stream.
        response = await client.get(second.url + "/v1/events", headers=headers)
        blocks = [b for b in response.text.split("\n\n") if b]
        assert blocks[0] == "retry: 5000"
        assert len(blocks) == 2
        lines = dict(line.split(": ", 1) for line in blocks[1].split("\n"))
        assert lines["event"] == "resync.required" and "id" not in lines
        assert json.loads(lines["data"])["reason"] == "epoch_mismatch"


async def test_keepalive(world, monkeypatch):
    monkeypatch.setattr(api_module, "KEEPALIVE_S", 0.2)
    async with Server(world) as srv, httpx.AsyncClient(timeout=20) as client:
        async with client.stream("GET", srv.url + "/v1/events", headers=auth()) as stream:
            items = await read_events(stream, 2, timeout=3)
        assert [i.get("comment") for i in items] == ["keepalive", "keepalive"]


async def test_slow_client_gets_resync_required(world, monkeypatch):
    from forgejo_relay import store as store_module

    monkeypatch.setattr(store_module, "SUBSCRIBER_QUEUE", 2)
    async with Server(world) as srv, httpx.AsyncClient(timeout=20) as client:
        async with client.stream("GET", srv.url + "/v1/events", headers=auth()) as stream:
            await asyncio.sleep(0.1)
            (subscriber,) = srv.app.state.store.subscribers
            for _ in range(5):  # emitted synchronously: the stream cannot drain in between
                srv.app.state.store.emit("resync.completed", {})
            items = await read_events(stream, 5, timeout=5)
        kinds = [i.get("event") for i in items]
        assert kinds[-1] == "resync.required"
        assert items[-1]["data"]["reason"] == "client_too_slow"
        assert subscriber.overflowed
