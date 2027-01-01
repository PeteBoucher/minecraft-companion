"""Where a trip goes: a structure of the right kind that nobody has been sent to before and, for a
village, one where people still live.

`locate` only ever answers with the nearest one, whatever state it's in. That sent the players back
to a village whose villagers had all been lost to zombies on an earlier adventure.
"""

import asyncio
import logging
import math
import sqlite3
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from .game import Found, Game

log = logging.getLogger(__name__)

MAX_TRAVEL = 2000  # don't send anyone to a structure or biome further than this
HOPELESS = 2 * MAX_TRAVEL  # locate's "nearest" can be this far off the real nearest; beyond it, give up
RELOCATE_S = 30  # on a structure trip, look this often for a closer one of the same kind
CLOSER_BY = 32  # blocks: a structure has to be at least this much closer to switch to it
ARRIVED = 40  # blocks from a structure's locate point that count as "there"
NEIGHBOURS = 400  # blocks: two places this close together aren't worth changing direction for
MIN_VILLAGERS = 4  # fewer than this and a village feels empty
MAX_CHECKS = 3  # villages to count villagers in per search (new ones, then visited ones): each loads its chunks
LOCATE_GAP_S = 0.1  # between the searches around the player, so the server gets to run a tick or two
COUNT_KEPT_S = 600  # trust a count this long
SEARCH_RINGS = (700, 1400)  # blocks around the player to search from too, to find more than the nearest
SAME_PLACE = 48  # blocks: locate gives the same spot each time, so this is generous
DIRECTIONS = ((0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1))


class Trips:
    def __init__(self, game: Game, path: Path | str = ":memory:", clock: Callable[[], float] = time.monotonic):
        self._game, self._clock = game, clock
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("CREATE TABLE IF NOT EXISTS visited (target TEXT NOT NULL, x INTEGER NOT NULL, "
                         "z INTEGER NOT NULL, at REAL NOT NULL, PRIMARY KEY (target, x, z))")
        self._db.commit()
        self._counts: dict[tuple[int, int], tuple[float, int]] = {}  # village -> (when, villagers)
        self._looked: dict = {}  # trip -> when we last looked for a closer structure

    def arrived(self, target: str, x: int, z: int) -> None:
        """A trip ended here, so the next one goes somewhere else."""
        self._db.execute("INSERT OR REPLACE INTO visited VALUES (?, ?, ?, ?)", (target, x, z, time.time()))
        self._db.commit()

    def visited(self, target: str, x: int, z: int) -> bool:
        return any(abs(vx - x) <= SAME_PLACE and abs(vz - z) <= SAME_PLACE for vx, vz in
                   self._db.execute("SELECT x, z FROM visited WHERE target = ?", (target,)))

    async def find(self, player: str, target: str, pos: tuple[float, float, float]) -> Found | None:
        """The nearest good destination within MAX_TRAVEL: a new one if there is one, or else one they've
        been to. A village has to have enough villagers either way; None if there's no such place."""
        nearest = await self._game.locate_structure(player, target)
        if nearest is None or nearest.distance > HOPELESS:
            return None  # searching around the player won't turn up anything in reach
        checks = [MAX_CHECKS]
        tried: set[tuple[int, int]] = set()
        found = {(nearest.x, nearest.z)}
        for ring in (0, *SEARCH_RINGS):
            if ring:
                for dx, dz in DIRECTIONS:
                    await asyncio.sleep(LOCATE_GAP_S)
                    scale = ring / (dx * dx + dz * dz) ** 0.5
                    spot = await self._game.locate_structure_from(
                        round(pos[0] + dx * scale), round(pos[2] + dz * scale), target)
                    if spot:
                        found.add((spot.x, spot.z))
            new = [f for f in self._in_reach(found - tried, pos) if not self.visited(target, f.x, f.z)]
            for place in new:
                tried.add((place.x, place.z))
                if await self._good(target, place, checks):
                    return place
        checks = [MAX_CHECKS]  # the new ones may have used theirs up
        for place in self._in_reach(found, pos):
            if self.visited(target, place.x, place.z) and await self._good(target, place, checks):
                return place
        return None

    async def closer(self, key, player: str, target: str, pos: tuple[float, float, float],
                     tx: int, tz: int, leading: bool = True) -> tuple[int, int] | None:
        """If another good, new structure is now clearly closer than the one the trip is going to, go
        there instead. One right next to it, or found by someone who isn't `leading` (the closest of the
        party), only counts once they're there: otherwise the trip keeps swapping between the two.
        Throttled per trip, since `locate` runs on the server thread."""
        now = self._clock()
        if now - self._looked.get(key, float("-inf")) < RELOCATE_S:
            return None
        self._looked[key] = now
        found = await self._game.locate_structure(player, target)
        if found is None or found.distance + CLOSER_BY >= _distance(pos, tx, tz):
            return None
        if found.distance > ARRIVED and (not leading or math.dist((found.x, found.z), (tx, tz)) < NEIGHBOURS):
            return None
        if self.visited(target, found.x, found.z) or not await self._good(target, found, [1]):
            return None
        return found.x, found.z

    def passed_over(self, target: str, x: int, z: int, going: Iterable[tuple[int, int] | None]) -> bool:
        """Whether Steve should keep quiet about this place. `going` is where the players around him are
        being sent for this kind of place: pointing out another one would lead them astray. With no such
        trip on, only a village we know is empty isn't worth a word."""
        trips = [spot for spot in going if spot is not None]
        if trips:
            return not any(abs(tx - x) <= SAME_PLACE and abs(tz - z) <= SAME_PLACE for tx, tz in trips)
        return target == "village" and self._counts.get((x, z), (0.0, None))[1] == 0

    @staticmethod
    def _in_reach(spots: set[tuple[int, int]], pos: tuple[float, float, float]) -> list[Found]:
        places = [Found(x, z, round(_distance(pos, x, z))) for x, z in spots]
        return sorted((p for p in places if p.distance <= MAX_TRAVEL), key=lambda p: p.distance)

    async def _good(self, target: str, place: Found, checks: list[int]) -> bool:
        if target != "village":
            return True
        spot = (place.x, place.z)
        when, count = self._counts.get(spot, (float("-inf"), None))
        if self._clock() - when >= COUNT_KEPT_S:
            if checks[0] <= 0:
                return False
            checks[0] -= 1
            count = await self._game.count_villagers(place.x, place.z, enough=MIN_VILLAGERS)
            if count is not None:  # unknown (slow to load) is no verdict: look again next time
                self._counts[spot] = (self._clock(), count)
            log.info("village at %s, %s: %s villagers", place.x, place.z, "unknown" if count is None else count)
        return count is not None and count >= MIN_VILLAGERS


def _distance(pos: tuple[float, float, float], x: float, z: float) -> float:
    return ((x - pos[0]) ** 2 + (z - pos[2]) ** 2) ** 0.5
