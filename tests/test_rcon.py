import asyncio
import struct

from brain.rcon import Rcon, encode


async def fake_server(password: str, responses: dict[str, list[str]]):
    """A tiny RCON server: auth, then answers each command with the given chunks and the sentinel."""

    async def read(reader):
        (n,) = struct.unpack("<i", await reader.readexactly(4))
        data = await reader.readexactly(n)
        i, t = struct.unpack("<ii", data[:8])
        return i, t, data[8:-2].decode()

    async def handle(reader, writer):
        try:
            while True:
                i, t, body = await read(reader)
                if t == 3:
                    writer.write(encode(i if body == password else -1, 2, ""))
                elif t == 2:
                    for chunk in responses.get(body, [""]):
                        writer.write(encode(i, 0, chunk))
                else:
                    writer.write(encode(i, 0, f"Unknown request {t}"))
                await writer.drain()
        except asyncio.IncompleteReadError:
            pass

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def test_command_joins_split_responses():
    async def go():
        server, port = await fake_server("pw", {"help": ["a" * 4096, "b" * 100], "list": ["There are 0"]})
        async with server:
            rcon = Rcon("127.0.0.1", port, "pw")
            assert await rcon.command("help") == "a" * 4096 + "b" * 100
            assert await rcon.command("list") == "There are 0"
            assert await rcon.command("nothing") == ""
            await rcon.close()

    asyncio.run(go())


def test_bad_password_raises():
    async def go():
        server, port = await fake_server("pw", {})
        async with server:
            rcon = Rcon("127.0.0.1", port, "wrong")
            try:
                await rcon.command("list")
            except Exception as e:
                return str(e)
            finally:
                await rcon.close()

    assert "authentication failed" in asyncio.run(go())
