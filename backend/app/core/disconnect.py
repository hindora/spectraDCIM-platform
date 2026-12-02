"""A read nobody is waiting for any more is stopped.

Leaving a page did not stop what it had asked for: the handler ran on and its
query ran to the end in Postgres, slowing the page the reader had gone to.
Here a GET whose client has hung up is cancelled, which cancels the statement
it is in (asyncpg sends Postgres the cancel) and gives back the connection.

GET only. A write that has started is finished whether or not its sender
stayed to hear about it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.core.logging import get_logger

log = get_logger(__name__)


class CancelOnDisconnect:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return
        first: Any = await receive()
        if first["type"] == "http.disconnect":
            return
        gone = asyncio.Event()
        pending = [first]

        async def replay() -> Any:
            if pending:
                return pending.pop()
            await gone.wait()
            return {"type": "http.disconnect"}

        async def watch() -> None:
            # A GET's body is of no interest; its sender hanging up is.
            while (await receive())["type"] != "http.disconnect":
                pass
            gone.set()

        work = asyncio.ensure_future(self.app(scope, replay, send))
        watcher = asyncio.ensure_future(watch())
        try:
            await asyncio.wait({work, watcher}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                work.cancel()
                await asyncio.wait({work})
                log.info("request abandoned", path=scope["path"])
            if not work.cancelled():
                # Its own failure is the server's to report, unless the
                # failure is only what being cancelled looked like.
                exc = work.exception()
                if exc is not None and not gone.is_set():
                    raise exc
        finally:
            watcher.cancel()
            if not work.done():  # the server itself is stopping
                work.cancel()
