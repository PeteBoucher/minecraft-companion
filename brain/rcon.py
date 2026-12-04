"""Minimal async RCON client for the Minecraft server.

Minecraft splits responses longer than 4096 bytes over several packets with the
same request id and never marks the last one. So every command is followed by a
sentinel packet of type 0, which the server answers with "Unknown request 0";
everything that arrives before that answer belongs to the command.
"""

import asyncio
import itertools
import logging
import struct

log = logging.getLogger(__name__)

AUTH, EXEC, SENTINEL = 3, 2, 0


class RconError(Exception):
    pass


def encode(request_id: int, kind: int, body: str) -> bytes:
    payload = struct.pack("<ii", request_id, kind) + body.encode() + b"\0\0"
    return struct.pack("<i", len(payload)) + payload


class Rcon:
    def __init__(self, host: str, port: int, password: str, timeout: float = 10.0):
        self._host, self._port, self._password, self._timeout = host, port, password, timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()

    async def command(self, command: str) -> str:
        """Run a server command and return its full output. Retries once on a dropped connection."""
        async with self._lock:
            for attempt in (1, 2):
                try:
                    if self._writer is None:
                        await self._connect()
                    return await asyncio.wait_for(self._exchange(command), self._timeout)
                except (OSError, asyncio.IncompleteReadError, TimeoutError) as e:
                    self._close()
                    if attempt == 2:
                        raise RconError(f"RCON failed: {e!r}") from e
                    log.info("RCON connection lost (%r), reconnecting", e)
        raise AssertionError("unreachable")

    async def _connect(self) -> None:
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self._host, self._port), self._timeout
        )
        request_id = next(self._ids)
        self._writer.write(encode(request_id, AUTH, self._password))
        await self._writer.drain()
        got_id, _, _ = await self._read_packet()
        if got_id == -1:
            self._close()
            raise RconError("RCON authentication failed (check RCON_PASSWORD)")

    async def _exchange(self, command: str) -> str:
        assert self._writer is not None
        command_id, sentinel_id = next(self._ids), next(self._ids)
        # One packet per read on the server side: it drops the connection if a second
        # packet arrives in the same TCP read. So the sentinel only goes out after the
        # first response packet; the server answers it after the rest of the response.
        self._writer.write(encode(command_id, EXEC, command))
        await self._writer.drain()
        parts = []
        sentinel_sent = False
        while True:
            got_id, _, body = await self._read_packet()
            if got_id == sentinel_id:
                return "".join(parts)
            if got_id == command_id:
                parts.append(body)
                if not sentinel_sent:
                    self._writer.write(encode(sentinel_id, SENTINEL, ""))
                    await self._writer.drain()
                    sentinel_sent = True

    async def _read_packet(self) -> tuple[int, int, str]:
        assert self._reader is not None
        (length,) = struct.unpack("<i", await self._reader.readexactly(4))
        data = await self._reader.readexactly(length)
        request_id, kind = struct.unpack("<ii", data[:8])
        return request_id, kind, data[8:-2].decode(errors="replace")

    async def close(self) -> None:
        async with self._lock:
            self._close()

    def _close(self) -> None:
        if self._writer is not None:
            self._writer.close()
        self._reader = self._writer = None
