"""FastAPI application factory.

The API never polls devices and never writes telemetry - both belong to other
processes. What it does own is reads, CRUD, authorisation and the WebSocket
fan-out.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import DBAPIError

from app import __version__
from app.api.v1 import api_router
from app.core import metrics
from app.core.config import get_settings
from app.core.disconnect import CancelOnDisconnect
from app.core.logging import configure_logging, get_logger
from app.db.session import dispose_engine
from app.services import topology as topology_service
from app.websocket.hub import ConnectionHub, set_hub

log = get_logger("api")


@asynccontextmanager


async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(service=settings.service_name)
    log.info("api starting", version=__version__, environment=settings.environment)

    # One hub per process, with a single Redis pattern subscription behind it.
    from redis.asyncio import Redis

    redis = Redis.from_url(settings.redis_url)
    hub = ConnectionHub(redis, coalesce_ms=settings.ws_coalesce_ms,
                        max_topics=settings.ws_max_topics)
    await hub.start()
    set_hub(hub)

    # The Power page's seven-day p95 is kept between reads, and read now if
    # it has gone stale: the server waits for it, not the first reader.
    from app.repositories import estate as estate_repo
    from app.services import power_p95_kept

    power_p95_kept.use(redis)
    await power_p95_kept.warm(estate_repo.power_p95)

    # And its NOW answer, read by one loop instead of by every open tab.
    from functools import partial

    from app.services import estate as estate_service
    from app.services import estate_ahead, power_live_kept, read_ahead

    power_live_kept.start(redis, partial(estate_service.power, live=True))
    # And what the Power and Thermal pages open with, one read at a time.
    read_ahead.start(redis, estate_ahead.ITEMS)

    # Scheduled discovery sweeps. Queued here, claimed and run by a collector.
    import asyncio

    from app.services import discovery_scheduler

    stop = asyncio.Event()
    scheduler = (asyncio.create_task(discovery_scheduler.run_forever(stop))
                 if settings.discovery_scheduler_enabled else None)

    yield

    stop.set()
    if scheduler is not None:
        scheduler.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await scheduler
    await hub.stop()
    set_hub(None)
    await topology_service.close_cache()
    # Before the store closes: a keeper left holding a closed store would
    # read as one whose store is failing.
    await power_live_kept.stop()
    await read_ahead.stop()
    power_p95_kept.use(None)
    await redis.aclose()
    await dispose_engine()
    log.info("api stopped")


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="DCIM Platform API",
        version=__version__,
        description=(
            "Inventory, state, telemetry and collector assignment for the DCIM "
            "platform. Telemetry arrives through the Go collector and the ingest "
            "worker; this service never polls devices."
        ),
        lifespan=lifespan,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["ETag"],
    )
    # JSON compresses about ten to one, and the big reads are JSON: an
    # incident with 292 conditions was 208 KB on the wire and took as long to
    # download as to build. Level 5: most of level 9's ratio at a fraction of
    # its time. Small bodies are left alone.
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - started
        # Query strings can carry a WebSocket ticket; log the path only.
        log.info("request", method=request.method, path=request.url.path,
                 status=response.status_code,
                 duration_ms=round(elapsed * 1000, 1))
        # The TEMPLATED path, resolved after routing: /devices/{id}, never
        # /devices/2f9c-... . Labelling with the raw path gives one time series
        # per device and takes the Prometheus install down with it.
        route = request.scope.get("route")
        path = getattr(route, "path", None) or "unmatched"
        metrics.api_requests.labels(method=request.method, path=path,
                                    status=str(response.status_code)).inc()
        metrics.api_duration.labels(method=request.method, path=path).observe(elapsed)
        return response

    # Added last, so outermost: it must see the client hang up first.
    app.add_middleware(CancelOnDisconnect)

    # Deliberately outside the /api/v1 prefix and unauthenticated, matching the
    # collector's own :9100/metrics. Prometheus scrapers do not carry JWTs, and
    # the metrics here are cardinality-disciplined enough to leak nothing about
    # individual devices. It still belongs on an internal network - this is a
    # deployment control, not an application one.
    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        from app.db.session import get_engine
        try:
            pool = get_engine().pool
            metrics.db_pool.labels(state="in_use").set(pool.checkedout())
            metrics.db_pool.labels(state="idle").set(pool.checkedin())
        except Exception:  # pragma: no cover - pool introspection is best effort
            pass
        return Response(content=metrics.render(), media_type=metrics.CONTENT_TYPE)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error", path=request.url.path, error=str(exc),
                  exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"type": "https://dcim/errors/internal",
                     "title": "Internal Server Error",
                     "status": 500,
                     "instance": request.url.path},
        )

    @app.exception_handler(DBAPIError)
    async def database_error(request: Request, exc: DBAPIError) -> JSONResponse:
        # Most ids here are UUIDs carried in the path as text and cast by the
        # query. "/devices/42" therefore failed in the DRIVER, as a DataError,
        # and came back as a 500 - a server fault reported for what is a wrong
        # address. One handler rather than a check in each of ~150 routes,
        # because the next route added would not have had the check either.
        param = malformed_path_id(exc, request.path_params)
        if param is None:
            return await unhandled(request, exc)
        log.info("malformed id in path", path=request.url.path, param=param)
        return JSONResponse(
            status_code=404,
            content={"type": "https://dcim/errors/not-found",
                     "title": "Not Found",
                     "status": 404,
                     "detail": f"{param} is not a valid id",
                     "instance": request.url.path},
        )

    app.include_router(api_router, prefix=settings.api_prefix)
    return app


def malformed_path_id(exc: DBAPIError, path_params: Mapping[str, Any]) -> str | None:
    """The path parameter a database error is complaining about, if it is one.

    Deliberately narrow. A DataError is also what a bug in our own SQL looks
    like, and that has to stay a 500 where somebody will see it. It is the
    caller's mistake only when BOTH hold: the driver or the server rejected a
    value as a UUID, and the rejected value is one the caller put in the path.

    The two wordings are the two places the cast can fail: asyncpg, encoding
    the argument (``invalid UUID '42'``), and PostgreSQL, casting text
    (``invalid input syntax for type uuid: "42"``).
    """
    text = str(exc.orig) if exc.orig is not None else str(exc)
    if "uuid" not in text.lower():
        return None
    for name, value in path_params.items():
        value = str(value)
        if value and (f"'{value}'" in text or f'"{value}"' in text):
            return name
    return None


app = create_app()
