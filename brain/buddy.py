"""Steve as a quest buddy. While he follows a player with a challenge (or an adventure step), the brain
regularly checks progress (cheering when it goes up), scouts for what the
challenge needs when the player seems stuck, and walks over to show them.
The body fights off hostile mobs on its own; here we only tell it which mobs
to leave for the player (their defeat challenge)."""

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

from .game import Game, compass
from .adventures import AdventureMaster
from .quests import Event, QuestMaster

log = logging.getLogger(__name__)

CHEER_GAP_S = 45  # at most one progress cheer per player this often
SCOUT_EVERY_S = 30
STUCK_S = 60  # only scout when the player hasn't made progress for this long
RETURN_EVERY_S = 15  # how often Steve checks his pockets for something the player dropped
REPEAT_FIND_S = 240  # don't point out the same spot again within this time
SAME_SPOT = 10  # blocks: finds closer than this to an earlier one are "the same spot"
ALREADY_THERE = 5  # blocks: the player is right next to it already
HINTS_BEFORE_REST = 2  # finds pointed out without any progress before Steve stops pointing things out...
HINT_REST_S = 600  # ...for this long (the player may be busy with something else)


class Body(Protocol):
    async def request(self, cmd: str, **params) -> dict: ...


class Buddy:
    def __init__(self, quests: QuestMaster, body: Body, game: Game, following: Callable[[], str | None],
                 call: Callable[[str], str] = lambda n: n, clock: Callable[[], float] = time.monotonic,
                 give_back: Callable[..., Awaitable[dict]] | None = None, adventures: AdventureMaster | None = None):
        self._give_back = give_back
        self._adventures = adventures
        self._last_return = float("-inf")
        self._quests, self._body, self._game = quests, body, game
        self._following, self._call, self._clock = following, call, clock
        self._last_cheer: dict[str, float] = {}
        self._last_progress: dict[str, float] = {}
        self._last_scout = float("-inf")
        self._shown: list[tuple[str, int, int, int, float]] = []
        self._spare: list[str] | None = None
        self._hints: dict[str, list[float]] = {}  # player -> when Steve pointed things out since their last progress
        self._told_ready: set[tuple[str, str]] = set()  # (player, challenge) already reminded to craft/smelt

    def started(self, player: str) -> None:
        """A challenge just started: give the player a minute before scouting for them."""
        self._last_progress[player] = self._clock()

    async def tick(self, online: set[str]) -> list[Event]:
        now = self._clock()
        out = []
        events = await self._quests.poll(online)
        if self._adventures:
            events += await self._adventures.poll(online)
        for event in events:
            self._last_progress[event.player] = now
            self._hints.pop(event.player, None)
            if event.kind != "progress" or now - self._last_cheer.get(event.player, float("-inf")) >= CHEER_GAP_S:
                self._last_cheer[event.player] = now
                out.append(event)

        player = self._following()
        if player in online and self._give_back and now - self._last_return >= RETURN_EVERY_S:
            # Following someone, Steve picks up whatever they (or the mobs he fights) drop. Tools, weapons and
            # armour go to them.
            self._last_return = now
            returned = await self._give_back(player, only_valuable=True)
            if returned.get("ok"):
                out.append(Event(player, "returned", returned["message"]))
        challenge = self._quests.challenge_of(player) if player in online else None
        if challenge is None and player in online and self._adventures:
            challenge = self._adventures.step_of(player)
        spare = [challenge.mob] if challenge and challenge.kind == "defeat" else []
        if spare != self._spare:
            result = await self._body.request("guard", spare=spare)
            self._spare = spare if result.get("ok") else None

        if (challenge is None or not (challenge.look_blocks or challenge.look_mobs) or out
                or now - self._last_scout < SCOUT_EVERY_S
                or now - self._last_progress.setdefault(player, now) < STUCK_S):
            return out
        self._last_scout = now
        if challenge.makes_from and challenge.has_enough(await self._game.inventory(player)):
            # They've got the ingredients; finding more ore won't help. Remind them how to finish, once.
            if (player, challenge.key) not in self._told_ready:
                self._told_ready.add((player, challenge.key))
                what = ", ".join(i.replace("_", " ") for i in challenge.makes_from)
                out.append(Event(player, "hint", f"{self._call(player)} already has enough {what} for their "
                                 f"challenge '{challenge.title}'; they just need to make it: {challenge.tip} "
                                 "Remind them how in one short sentence; don't send them to find more."))
            return out
        hints = [t for t in self._hints.get(player, []) if now - t < HINT_REST_S]
        self._hints[player] = hints
        if len(hints) >= HINTS_BEFORE_REST:
            return out
        hint = await self._scout(player, list(challenge.look_blocks), list(challenge.look_mobs), now)
        if hint:
            hints.append(now)
            out.append(Event(player, "hint", hint))
        return out

    async def _scout(self, player: str, blocks: list[str], mobs: list[str], now: float) -> str | None:
        result = await self._body.request("scout", blocks=blocks, mobs=mobs, radius=24)
        if not result.get("ok"):
            return None
        found = result["found"]
        name, x, y, z = found["name"], found["x"], found["y"], found["z"]
        self._shown = [s for s in self._shown if now - s[4] < REPEAT_FIND_S]
        if any(s[0] == name and abs(s[1] - x) + abs(s[2] - y) + abs(s[3] - z) < SAME_SPOT for s in self._shown):
            return None
        self._shown.append((name, x, y, z, now))
        pos = await self._game.position(player)
        if pos is None:
            return None
        dx, dz = x + 0.5 - pos[0], z + 0.5 - pos[2]
        distance = round((dx * dx + (y - pos[1]) ** 2 + dz * dz) ** 0.5)
        if distance <= ALREADY_THERE:
            return None
        what, who = name.replace("_", " "), self._call(player)
        action = ""
        if found["kind"] == "block":
            shown = await self._body.request("show", x=x, y=y, z=z, username=player)
            if shown.get("ok"):
                action = " Your body is walking over there to show them."
        height = "" if abs(y - pos[1]) < 3 else (f", {round(y - pos[1])} blocks higher" if y > pos[1] else
                                               f", {round(pos[1] - y)} blocks lower")
        log.info("scouted %s %s blocks %s of %s", what, distance, compass(dx, dz), player)
        return (f"You spotted {what} about {distance} blocks {compass(dx, dz)} of {who}{height}, "
                f"which they need for their challenge.{action} Tell them in one short sentence, with the direction "
                f"(no Y-levels or coordinates).")
