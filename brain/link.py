"""Connection to the Node body (newline-delimited JSON over TCP)."""

import asyncio
import itertools
import json
import logging
from collections.abc import AsyncIterator

log = logging.getLogger(__name__)


class BodyLink:
    def __init__(self, host: str, port: int):
        self._host, self._port = host, port
        self._writer: asyncio.StreamWriter | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}

    async def events(self) -> AsyncIterator[dict]:
        """Yield body events forever, reconnecting when the body restarts."""
        while True:
            try:
                reader, self._writer = await asyncio.open_connection(self._host, self._port)
            except OSError:
                log.info("body not reachable on %s:%s, retrying", self._host, self._port)
                await asyncio.sleep(3)
                continue
            log.info("connected to body")
            yield {"type": "link_up"}  # the body may have spawned (and players joined) before we connected
            try:
                while line := await reader.readline():
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        log.warning("bad line from body: %r", line)
                        continue
                    if event.get("type") == "result":
                        future = self._pending.pop(event.get("id"), None)
                        if future and not future.done():
                            future.set_result(event)
                        continue
                    yield event
            except ConnectionError:
                pass
            log.info("body link closed")
            self._writer = None
            for future in self._pending.values():
                if not future.done():
                    future.set_result({"ok": False, "message": "lost connection to body"})
            self._pending.clear()
            await asyncio.sleep(1)

    async def send(self, **command) -> None:
        if self._writer is None:
            return
        self._writer.write((json.dumps(command) + "\n").encode())
        await self._writer.drain()

    async def request(self, cmd: str, timeout: float = 5.0, **params) -> dict:
        """Send a command that the body answers with {ok, message}."""
        if self._writer is None:
            return {"ok": False, "message": "body not connected"}
        request_id = next(self._ids)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self.send(id=request_id, cmd=cmd, **params)
        try:
            result = await asyncio.wait_for(future, timeout)
        except TimeoutError:
            self._pending.pop(request_id, None)
            return {"ok": False, "message": "body did not answer"}
        # Keep everything the body sent (scout's `found`, the world's time and weather, ...).
        return {**{k: v for k, v in result.items() if k not in ("type", "id")},
                "ok": bool(result.get("ok")), "message": result.get("message", "")}

    async def chat(self, text: str) -> None:
        await self.send(cmd="chat", text=text)

    async def whisper(self, username: str, text: str) -> None:
        await self.send(cmd="whisper", username=username, text=text)
