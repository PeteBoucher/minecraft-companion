"""Steve's nights and goodbyes, like a player's: he goes to bed when the players do, and logs off
once they've all left for a while, back on when someone joins.

Left alone overnight he was hunted by phantoms (they come for players who haven't slept in three
nights, and he never slept), died again and again, and each time respawned at the world spawn,
thousands of blocks from home: he had no bed. Sleeping fixes both (a bed is a respawn point), and
logged off there's nothing to hunt him.

Polled over RCON, not from body events: while he's logged off the body hears nothing, and
mineflayer doesn't say when another player gets into bed.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

log = logging.getLogger(__name__)

LEAVE_AFTER_S = 300  # nobody online this long: he logs off
JOIN_RETRY_S = 30  # between two "join" asks, in case one got lost
BED_FROM, BED_UNTIL = 12542, 23459  # ticks into the day when a bed can be slept in (mineflayer's and the game's)
BED_TRIES = 3  # per bedtime, for passing reasons (monsters about, couldn't get there)
NO_BED = "Good night! I'd sleep too, but there's no spare bed near me. Put one down and I'll use it."
MONSTERS = "I can't sleep, there are monsters nearby!"


class RestGame(Protocol):
    @property
    def bot_name(self) -> str: ...
    async def online(self) -> list[str]: ...
    async def sleeping(self, player: str) -> bool: ...
    async def anyone_in_bed(self, but: str) -> bool: ...
    async def set_sleep_percentage(self, percent: int) -> None: ...


class Body(Protocol):
    async def request(self, cmd: str, timeout: float = 5.0, **params) -> dict: ...


async def _nothing() -> None:
    return None


class Rest:
    """`tick` every few seconds: logging off and on. `bedtime` every second: the night skips about
    5 s after the players lie down, so a slower look found it morning already (playtest).
    While he heads for bed, `holding` is True and the night waits for him (sleep percentage 100);
    `release` sets it back to the players-only value, whether he made it or not."""

    def __init__(self, game: RestGame, body: Body, busy: Callable[[], bool] = lambda: False,
                 release: Callable[[], Awaitable[None]] = _nothing, clock: Callable[[], float] = time.monotonic):
        self._game, self._body, self._busy, self._release, self._clock = game, body, busy, release, clock
        self.present = True  # Steve is in the game (as of the last look)
        self.holding = False  # the night is waiting for Steve to get into bed
        self._alone_since: float | None = None
        self._asked_join = float("-inf")
        self._bed_tries = 0
        self._in_bed = False  # he went to bed (so he gets up when the players do)
        self._said: set[str] = set()  # lines said this bedtime

    async def tick(self) -> None:
        """Everyone gone a while: log off. Someone back: log on."""
        online = await self._game.online()
        bot = self._game.bot_name.lower()
        humans = [p for p in online if p.lower() != bot]
        self.present = len(humans) < len(online)
        now = self._clock()
        if humans:
            self._alone_since = None
        elif self._alone_since is None:
            self._alone_since = now
        if not humans:
            if self.present and now - self._alone_since >= LEAVE_AFTER_S and not self._busy():
                result = await self._body.request("leave")
                log.info("everyone left %d s ago: %s", now - self._alone_since, result["message"])
                self.present = False
        elif not self.present and now - self._asked_join >= JOIN_RETRY_S:
            self._asked_join = now
            result = await self._body.request("join")
            log.info("%s online: %s", ", ".join(humans), result["message"])

    async def _night(self) -> bool:
        """When players can sleep: night, or a thunderstorm. Asked of the body (no server load), so
        the every-second look at the beds only touches the server after nightfall."""
        world = await self._body.request("world")
        if not world["ok"]:
            return False
        return bool(world.get("thunder")) or BED_FROM <= int(world.get("time", 0)) <= BED_UNTIL

    async def bedtime(self) -> list[str]:
        """A player in bed: Steve too. Nobody: up he gets. -> lines for Steve to say (exactly)."""
        if not self.present:
            return []
        if not await self._night():
            self._bed_tries, self._said, self._in_bed = 0, set(), False  # morning: he got up by himself
            return []
        bot = self._game.bot_name
        if not await self._game.anyone_in_bed(but=bot):
            self._bed_tries, self._said = 0, set()
            if self._in_bed:
                self._in_bed = False
                if await self._game.sleeping(bot):  # they got up before morning
                    result = await self._body.request("wake")
                    log.info("the players got up: Steve %s", result["message"])
            return []
        if self._in_bed or self._bed_tries >= BED_TRIES or self._busy():
            return []  # on an errand he carries on, and the night skips without him
        self.holding = True
        try:
            await self._game.set_sleep_percentage(100)  # everyone, Steve too: the night waits for him
            result = await self._body.request("sleep", timeout=60)
        finally:
            self.holding = False
            await self._release()
        reason = result.get("reason")
        log.info("a player went to bed; Steve: %s", result["message"])
        if result["ok"]:
            self._in_bed = True
            return []
        self._bed_tries += 1
        if reason in ("no_bed", "not_night", "error", "busy"):
            self._bed_tries = BED_TRIES  # trying again won't help tonight
        line = {"no_bed": NO_BED, "monsters": MONSTERS}.get(str(reason))
        if line and line not in self._said:
            self._said.add(line)
            return [line]
        return []
