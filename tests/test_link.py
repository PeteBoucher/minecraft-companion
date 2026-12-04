import asyncio
import json

from brain.link import BodyLink


def test_request_returns_everything_the_body_sent():
    """A fake body over real TCP: results keep their extra fields (scout's `found` was being dropped)."""
    async def scenario():
        async def body(reader, writer):
            msg = json.loads(await reader.readline())
            reply = {"type": "result", "id": msg["id"], "ok": True, "message": "found coal ore",
                     "found": {"kind": "block", "name": "coal_ore", "x": 1, "y": 2, "z": 3}}
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()

        server = await asyncio.start_server(body, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        link = BodyLink("127.0.0.1", port)
        events = link.events()
        assert (await anext(events))["type"] == "link_up"
        pump = asyncio.create_task(anext(events))  # keeps reading so the result arrives
        result = await link.request("scout", blocks=["coal_ore"])
        pump.cancel()
        server.close()
        return result

    result = asyncio.run(scenario())
    assert result == {"ok": True, "message": "found coal ore",
                      "found": {"kind": "block", "name": "coal_ore", "x": 1, "y": 2, "z": 3}}
