"""HTTP surface: health, consumer API, SSE and the Forgejo webhook."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import __version__
from .auth import BearerAuth
from .clock import Clock, RealClock, iso_utc
from .config import RelayConfig
from .forgejo import ForgejoClient
from .model import public_view
from .store import Event, Store, Subscriber
from .sync import FatalIdentityError, Syncer
from .webhooks import MAX_BODY_BYTES, WebhookProcessor, WebhookRejected

log = logging.getLogger("forgejo_relay.api")

MAX_STREAMS = 32
KEEPALIVE_S = 15.0
PULLS_PARAMS = frozenset({"owner", "repo", "label", "draft", "state", "include"})
# The public OpenAPI document (first-party well-known standard): exact path,
# GET/HEAD only, no authentication, like /healthz.
OPENAPI_PATH = "/.well-known/openapi.json"
OPENAPI_CACHE_CONTROL = "public, max-age=300"


def _error(status: int, error: str, **extra: Any) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"error": error, **extra}, status_code=status, headers=headers)


def _json(data: Any) -> str:
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def _frame(event: Event) -> bytes:
    return (
        f"id: {event.data['epoch']}:{event.revision}\n"
        f"event: {event.type}\n"
        f"data: {_json(event.data)}\n\n"
    ).encode()


def _resync_required(store: Store, reason: str) -> bytes:
    data = {
        "type": "resync.required",
        "epoch": store.epoch,
        "revision": store.revision,
        "reason": reason,
    }
    return f"event: resync.required\ndata: {_json(data)}\n\n".encode()


def build_app(
    config: RelayConfig,
    clock: Clock | None = None,
    forgejo_transport: httpx.AsyncBaseTransport | None = None,
    start_sync: bool = True,
) -> FastAPI:
    clock = clock or RealClock()
    store = Store(clock)
    forgejo = ForgejoClient(
        config.forgejo.api_base_url, config.forgejo.token, clock, transport=forgejo_transport
    )
    syncer = Syncer(
        store,
        forgejo,
        clock,
        config.forgejo.allowed_owners,
        config.forgejo.expected_username,
    )
    auth = BearerAuth({label: c.token_sha256 for label, c in config.consumers.items()})
    webhooks = WebhookProcessor(config.webhook.secret, syncer)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        task = None
        if start_sync:
            task = asyncio.create_task(_run_syncer(app, syncer))
        app.state.sync_task = task
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            await forgejo.close()

    # The OpenAPI document is served only at OPENAPI_PATH; FastAPI's own
    # /docs, /redoc and /openapi.json routes stay disabled.
    app = FastAPI(
        title="forgejo-relay",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.store = store
    app.state.syncer = syncer
    app.state.forgejo = forgejo
    app.state.webhooks = webhooks
    app.state.exit_code = 0
    app.state.server = None

    def consumer(request: Request) -> str | None:
        return auth.identify(request.headers.get("authorization"))

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"status": syncer.status(), "version": __version__, "epoch": store.epoch}

    @app.api_route(OPENAPI_PATH, methods=["GET", "HEAD"], include_in_schema=False)
    async def openapi_document() -> JSONResponse:
        return JSONResponse(app.openapi(), headers={"Cache-Control": OPENAPI_CACHE_CONTROL})

    @app.get("/v1/status")
    async def status(request: Request) -> Response:
        if consumer(request) is None:
            return _error(401, "unauthorized")
        state = syncer.state
        counters = dict(vars(state.counters))
        counters.update(
            forgejo_requests=forgejo.requests,
            forgejo_request_errors=forgejo.request_errors,
            stale_observations=store.stale_observations,
        )
        return JSONResponse(
            {
                "status": syncer.status(),
                "version": __version__,
                "epoch": store.epoch,
                "revision": store.revision,
                "started_at": iso_utc(state.started_at),
                "synced_at": iso_utc(state.synced_at),
                "stale": syncer.is_stale(),
                "last_webhook_at": iso_utc(state.last_webhook_at),
                "consecutive_resync_failures": state.consecutive_resync_failures,
                "last_resync": state.last_resync,
                "pulls": len(store),
                "sse_clients": len(store.subscribers),
                "counters": counters,
            }
        )

    @app.get("/v1/pulls")
    async def pulls(request: Request) -> Response:
        if consumer(request) is None:
            return _error(401, "unauthorized")
        params = request.query_params.multi_items()
        for name, _ in params:
            if name not in PULLS_PARAMS:
                return _error(400, "unknown_parameter", parameter=name)
        owners = {v.casefold() for k, v in params if k == "owner"}
        repos = {v.casefold() for k, v in params if k == "repo"}
        labels = [v for k, v in params if k == "label"]
        draft = include_body = None
        for name in ("draft", "state", "include"):
            values = [v for k, v in params if k == name]
            if len(values) > 1:
                return _error(400, "invalid_parameter", parameter=name)
            if not values:
                continue
            value = values[0]
            if name == "draft":
                if value not in ("true", "false"):
                    return _error(400, "invalid_parameter", parameter=name)
                draft = value == "true"
            elif name == "state" and value != "open":
                return _error(400, "invalid_parameter", parameter=name)
            elif name == "include":
                if value != "body":
                    return _error(400, "invalid_parameter", parameter=name)
                include_body = True
        if not store.ready:
            return _error(503, "not_ready")
        selected = []
        for record in store.records():
            if owners and record["owner"].casefold() not in owners:
                continue
            if repos and record["repo_full_name"].casefold() not in repos:
                continue
            if labels:
                names = {label["name"] for label in record["labels"]}
                if not all(label in names for label in labels):
                    continue
            if draft is not None and record["draft"] is not draft:
                continue
            selected.append(public_view(record, include_body=bool(include_body)))
        return JSONResponse(
            {
                "epoch": store.epoch,
                "revision": store.revision,
                "synced_at": iso_utc(syncer.state.synced_at),
                "last_webhook_at": iso_utc(syncer.state.last_webhook_at),
                "stale": syncer.is_stale(),
                "pulls": selected,
            }
        )

    @app.get("/v1/pulls/{owner}/{repo}/{number}")
    async def pull(request: Request, owner: str, repo: str, number: int) -> Response:
        if consumer(request) is None:
            return _error(401, "unauthorized")
        if not store.ready:
            return _error(503, "not_ready")
        wanted = f"{owner}/{repo}".casefold()
        for record in store.records():
            if record["repo_full_name"].casefold() == wanted and record["number"] == number:
                return JSONResponse(
                    {
                        "epoch": store.epoch,
                        "revision": store.revision,
                        "pull": public_view(record, include_body=True),
                    }
                )
        return _error(404, "not_found")

    @app.get("/v1/events")
    async def events(request: Request) -> Response:
        if consumer(request) is None:
            return _error(401, "unauthorized")
        if not store.ready:
            return _error(503, "not_ready")
        if len(store.subscribers) >= MAX_STREAMS:
            return _error(503, "too_many_streams")
        last_event_id = request.headers.get("last-event-id")
        return StreamingResponse(
            _stream(store, last_event_id),
            media_type="text/event-stream; charset=utf-8",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/webhooks/forgejo")
    async def webhook(request: Request) -> Response:
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            syncer.state.counters.webhooks_rejected_other += 1
            return _error(413, "payload_too_large")
        chunks = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                syncer.state.counters.webhooks_rejected_other += 1
                return _error(413, "payload_too_large")
            chunks.append(chunk)
        try:
            outcome = webhooks.handle(request.headers, b"".join(chunks))
        except WebhookRejected as exc:
            return JSONResponse({"error": exc.error}, status_code=exc.status)
        return JSONResponse({"status": outcome}, status_code=202)

    return app


async def _stream(store: Store, last_event_id: str | None) -> AsyncIterator[bytes]:
    # Decision and registration happen before the first await, so no event can
    # fall between the replay slice and the live queue.
    outcome, replay = store.replay_decision(last_event_id)
    if outcome not in ("live", "replay"):
        yield b"retry: 5000\n\n" + _resync_required(store, outcome)
        return
    subscriber = Subscriber()
    store.subscribers.add(subscriber)
    try:
        yield b"retry: 5000\n\n"
        for event in replay:
            yield _frame(event)
        while True:
            if subscriber.overflowed:
                yield _resync_required(store, "client_too_slow")
                return
            try:
                event = await asyncio.wait_for(subscriber.queue.get(), timeout=KEEPALIVE_S)
            except TimeoutError:
                yield b": keepalive\n\n"
                continue
            if subscriber.overflowed:
                yield _resync_required(store, "client_too_slow")
                return
            yield _frame(event)
    finally:
        store.subscribers.discard(subscriber)


async def _run_syncer(app: FastAPI, syncer: Syncer) -> None:
    try:
        await syncer.run()
    except FatalIdentityError as exc:
        log.error("fatal: forgejo identity check failed reason=%s", exc)
        app.state.exit_code = 2
        server = app.state.server
        if server is not None:
            server.should_exit = True
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("sync task crashed")
        app.state.exit_code = 3
        server = app.state.server
        if server is not None:
            server.should_exit = True
