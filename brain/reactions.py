"""Steve speaks up on his own when something happens: a player dies, gets hurt, earns an advancement,
night falls, the weather turns, or they wander into a new biome or near a structure.

Things about a player (death, health, advancements) reach them wherever they are. Things about the
surroundings (weather, nightfall, biomes, structures, the Nether) are only worth saying to players
near Steve, who can see the same thing; nobody near him, nothing said.

Events from the body (deaths, advancements, weather, dusk) and the brain's own regular look at
each player (health, dimension, biome, nearby structures) become Reactions in a short queue.
`tick` hands back at most one per call, so Steve never fires off a burst: urgent ones (a death,
low health) go first and right away; the rest wait for a gap and are dropped if they go stale.
"""

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from .game import DIMENSION_NAMES, DRY_BIOMES, SNOWY_BIOMES, Game, compass

log = logging.getLogger(__name__)

NEAR_STEVE = 32  # blocks: close enough to share the view
GAP_S = 25  # between two reactions (urgent ones excepted)
QUIET_S = 8  # since Steve last said anything, so he doesn't talk over himself or a conversation
STALE_S = 45  # a reaction that waited this long isn't news any more
LOW_HEALTH = 6.0  # 3 hearts
HEALTH_OK = 10.0  # the low-health warning re-arms once they're back above this
HEALTH_GAP_S = 120
RAIN_GAP_S = 600
BIOME_GAP_S = 120  # per player, between two biome reactions
SAME_BIOME_S = 1800  # don't name the same biome to the same player again within this
STRUCTURE_NEAR = 96  # blocks: close enough to see from a hill
ALREADY_THERE = 24  # blocks: they're in it already (their home village), so it isn't news
MOVED = 24  # re-check a structure for a player once they've moved this far since the last check
DIG_SPOT_GAP_S = 600  # one "use a brush" tip per player per dig site visit
DIG_BROKE_GAP_S = 180  # after "you broke one!", give them time to make a brush
BRUSH_RECIPE = ("A brush is 1 feather, 1 copper ingot and 1 stick stacked in a column on a crafting table; "
                "then hold right-click on the block until the treasure pops out.")
# Low-health warnings skip the model: they have to land while the player can still act on them.
HEALTH_LINES = [
    "{who}, you're down to {hearts}! Back off and eat something, quick!",
    "Whoa, {who}, only {hearts} left! Run away and munch some food!",
    "{who}! Danger zone, {hearts}! Get clear and eat to heal up!",
    "Careful, {who}, {hearts}! Step back and grab a snack, NOW!",
]
HURT = "You (Steve) are badly hurt"
DEATH_WAIT_S = 30  # wait this long for a respawn before reacting without directions
DEATH_POLL_S = 2
QUIET_BIOMES = {"river", "frozen_river", "beach", "snowy_beach", "stony_shore"}  # crossing these isn't news
# What Steve looks out for, per dimension (keys of game.STRUCTURES). Underground ones (mineshafts,
# trial chambers, ancient cities, strongholds) can't be seen from the surface, so they're left out.
LOOKOUT = {
    "overworld": ["village", "ruined_portal", "shipwreck", "desert_pyramid", "jungle_pyramid", "igloo",
                  "swamp_hut", "pillager_outpost", "trail_ruins", "ocean_monument", "woodland_mansion"],
    "the_nether": ["nether_fortress", "bastion_remnant"],
    "the_end": ["end_city"],
}
NICE_NAMES = {"desert_pyramid": "desert temple", "jungle_pyramid": "jungle temple", "swamp_hut": "witch hut",
              "bastion_remnant": "bastion", "trail_ruins": "trail ruins"}
DANGER = {"pillager_outpost": "pillagers", "woodland_mansion": "illagers", "nether_fortress": "blazes",
          "bastion_remnant": "piglin brutes", "swamp_hut": "a witch"}
SEEN_FILE = Path(__file__).resolve().parent.parent / "data" / "seen_structures.json"

URGENT, WARN, CHEER, SCENERY = 0, 1, 2, 3  # priorities: lower goes first


@dataclass
class Reaction:
    player: str  # "" when it's for everyone (night, weather)
    fact: str  # what happened, kept in Steve's history
    how: str  # how Steve should react
    say: str = ""  # an exact line posted after his reply (directions with numbers)
    priority: int = SCENERY
    at: float = 0.0
    gesture: str = ""  # body language to go with it ("celebrate")
    canned: bool = False  # post `say` as Steve's whole line, straight away: no model, no waiting to speak


@dataclass
class Seen:
    """What the brain last knew about a player."""
    dimension: str | None = None
    biome: str | None = None
    pos: tuple[float, float, float] | None = None
    near: bool = False  # near Steve, as of the last look
    health_armed: bool = True
    last_health: float = float("-inf")
    last_biome: float = float("-inf")
    named: dict[str, float] = field(default_factory=dict)  # biome -> when Steve last named it
    checked: dict[str, tuple[float, float, float]] = field(default_factory=dict)  # structure -> where we looked


class Reactions:
    def __init__(self, game: Game, call: Callable[[str], str] = lambda n: n,
                 last_spoke: Callable[[], float] = lambda: float("-inf"),
                 clock: Callable[[], float] = time.monotonic, seen_file: Path | None = SEEN_FILE,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 choice: Callable[[list[str]], str] = random.choice,
                 passed_over: Callable[[list[str], str, int, int], bool] = lambda players, structure, x, z: False):
        self._passed_over = passed_over  # (players near Steve, structure, x, z): not one to point out
        self._choice = choice
        self._game, self._call, self._last_spoke, self._clock = game, call, last_spoke, clock
        self._sleep = sleep
        self._queue: list[Reaction] = []
        self._players: dict[str, Seen] = {}
        self._last = float("-inf")
        self._raining = self._thunder = False
        self._rain_started = False
        self._last_rain = float("-inf")
        self._turn = 0  # round-robin over (player, structure) pairs: one locate per tick
        self._seen_file = seen_file
        self._seen = self._load_seen()
        self._tasks: set[asyncio.Task] = set()
        self._steve: tuple[str | None, tuple[float, float, float] | None] = (None, None)
        self._dig_said: dict[str, dict[str, float]] = {}  # player -> {"spotted"/"broke": when}

    # ---- events from the body ----

    def _dig_site(self, player: str, what: str, block: str) -> None:
        """Archaeology: suspicious gravel/sand only gives up its treasure to a brush."""
        now = self._clock()
        last = self._dig_said.get(player, {})
        if now - last.get("broke", float("-inf")) < DIG_BROKE_GAP_S:
            return  # just told them; let them get a brush
        if what == "spotted" and now - last.get("spotted", float("-inf")) < DIG_SPOT_GAP_S:
            return
        self._dig_said.setdefault(player, {})[what] = now
        task = asyncio.create_task(self._dig_tip(player, what, block))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _dig_tip(self, player: str, what: str, block: str) -> None:
        try:
            who, stuff = self._call(player), block.replace("suspicious_", "suspicious ")
            has_brush = (await self._game.inventory(player)).get("brush", 0) > 0
            how = ("They have a brush: hold it and keep right-clicking the block until the treasure pops out."
                   if has_brush else BRUSH_RECIPE)
            if what == "broke":
                self._push(Reaction(player, f"{who} just broke {stuff} with a tool or their hand, which destroys the "
                                            "treasure hidden inside (pottery sherds, armor trims, emeralds...)",
                                    f"Gently tell them in one short sentence to use a brush instead. {how}",
                                    priority=WARN))
            else:
                self._push(Reaction(player, f"There's {stuff} right by {who}: ancient ruins hide treasure inside it, "
                                            "like pottery sherds and armor trims",
                                    f"Tell them excitedly in one short sentence to use a brush on it, never a shovel. {how}",
                                    priority=CHEER))
        except Exception:
            log.exception("dig tip for %s failed", player)

    def _crater(self, event: dict) -> None:
        """He filled a creeper crater (our convention), or couldn't: a word to whoever he's with."""
        reason, placed, left = str(event.get("reason")), int(event.get("placed", 0)), int(event.get("left", 0))
        user = str(event.get("username") or "")
        if reason == "done" and placed:
            self._push(Reaction(user, f"A creeper blew a hole in the ground and you (Steve) filled it with {placed} dirt "
                                      "(it will grow grass again)",
                                "Say so in one short, cheerful sentence.", priority=SCENERY))
        elif reason in ("no_dirt", "out_of_dirt") and user:
            more = f"{left} more dirt" if left else "some dirt"
            self._push(Reaction(user, f"A creeper blew a hole in the ground nearby and you (Steve) need {more} to fill "
                                      "it; dirt given to you (or that you gather) and you'll fill it",
                                "Say so in one short sentence.", priority=SCENERY))

    def on_body(self, event: dict) -> None:
        kind, user = event.get("type"), event.get("username", "")
        if kind == "death" and user == self._game.bot_name:
            text = str(event.get("text") or "").replace(user, "Steve") or "Steve died"
            # "badly hurt" a moment ago is old news now (he said it as he died, and it made no sense)
            self._queue = [r for r in self._queue if not r.fact.startswith(HURT)]
            self._push(Reaction("", f"You (Steve) just died: {text}. You respawned at your "
                                    "bed (or the world spawn if you have none); you'll be back with the players soon",
                                "Say in one short sentence that you died and what got you, with a brave joke "
                                "(you're fine!).", priority=URGENT))
        elif kind == "all_clear" and user:
            left = int(event.get("left", 0))
            rest = (f"; {left} more are out of his reach (up high or behind walls)" if left else "")
            self._push(Reaction(user, f"You (Steve) helped {self._call(user)} fight off the mobs around them and "
                                      f"it's all clear now{rest}",
                                "Say so in one short, triumphant sentence.", priority=CHEER))
        elif kind == "crater":
            self._crater(event)
        elif kind == "dig_site" and user:
            self._dig_site(user, str(event.get("what")), str(event.get("block") or "suspicious_gravel"))
        elif kind == "hurt":
            self._push(Reaction("", f"{HURT} ({event.get('health', '?')} of 20 health), so your body "
                                    "stopped fighting and is staying close to the players while it heals",
                                "Say so in one short, dramatic but funny sentence and tell them to watch out.",
                                priority=WARN))
        elif kind == "death" and user:
            task = asyncio.create_task(self._death(user, event.get("text", "")))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif kind == "advancement" and user and event.get("title"):
            who = self._call(user)
            self._push(Reaction(user, f'{who} just earned the advancement "{event["title"]}"',
                                "Celebrate it by name in one short, excited sentence.", priority=CHEER,
                                gesture="celebrate"))
        elif kind == "weather":
            raining = bool(event.get("raining"))
            thunder = raining and bool(event.get("thunder"))  # no rain, no storm (thunder level alone drifts)
            if thunder and not self._thunder and self._near_in("overworld"):
                self._push(Reaction("", "A thunderstorm just started",
                                    "Warn everyone in one short sentence to get under a roof, lightning is dangerous!",
                                    priority=WARN))
            elif raining and not self._raining:
                self._rain_started = True  # rain or snow depends on where everyone is: worked out in tick
            self._raining, self._thunder = raining, thunder
        elif kind == "dusk" and str(event.get("dimension", "overworld")).endswith("overworld"):
            if self._near_in("overworld"):
                self._push(Reaction("", "The sun is setting and monsters come out at night",
                                    "Remind everyone in one short sentence to sleep in a bed or build a little shelter on the "
                                    "surface with a torch inside (not to hide in a cave: caves are dark and full of monsters).",
                                    priority=WARN))

    async def _death(self, player: str, text: str) -> None:
        who = self._call(player)
        try:
            death = await self._game.last_death(player)
            keep = await self._game.keep_inventory()
            pos = None
            waited = 0.0
            while waited < DEATH_WAIT_S:  # directions only make sense from where they respawn
                await self._sleep(DEATH_POLL_S)
                waited += DEATH_POLL_S
                health = await self._game.health(player)
                if health is None:
                    return  # they left
                if health > 0:
                    pos = await self._game.position(player)
                    break
            say = ""
            if death and not keep:
                dim, x, y, z = death
                here = await self._game.dimension(player) if pos else None
                if pos and here == dim:
                    dx, dz = x + 0.5 - pos[0], z + 0.5 - pos[2]
                    distance = round((dx * dx + dz * dz) ** 0.5)
                    if distance > 8:
                        say = (f"{who}, your things are about {distance} blocks {compass(dx, dz)} of you. "
                               f"Hurry, dropped items vanish after 5 minutes!")
                elif pos:
                    say = f"{who}, your things are in {DIMENSION_NAMES.get(dim, dim)}. Dropped items vanish after 5 minutes!"
            text = text.replace(player, who) if text else f"{who} died"
            self._push(Reaction(player, f"{who} just died ({text})",
                                "Comfort them kindly and cheerfully in one short sentence.", say, priority=URGENT))
        except Exception:
            log.exception("death reaction for %s failed", player)

    # ---- the regular look ----

    async def tick(self, online: set[str]) -> list[Reaction]:
        for gone in set(self._players) - online:
            del self._players[gone]
        try:
            self._steve = await self._game.bot_where()
        except Exception:
            log.exception("could not find Steve")
            self._steve = (None, None)
        for player in sorted(online):
            try:
                await self._look(player)
            except Exception:
                log.exception("could not check on %s", player)
        if any(r.priority == URGENT for r in self._queue):
            return self._pick()  # don't hold a warning up behind the slow structure lookout
        if self._rain_started:
            self._rain_started = False
            self._rain()
        try:
            await self._lookout(sorted(online))
        except Exception:
            log.exception("structure lookout failed")
        return self._pick()

    async def _look(self, player: str) -> None:
        seen = self._players.setdefault(player, Seen())
        now, who = self._clock(), self._call(player)
        health = await self._game.health(player)
        if health is None:
            return
        if 0 < health <= LOW_HEALTH and seen.health_armed and now - seen.last_health >= HEALTH_GAP_S:
            seen.health_armed, seen.last_health = False, now
            hearts = max(1, round(health / 2))
            hearts = f"{hearts} heart{'s' if hearts > 1 else ''}"
            self._push(Reaction(player, f"{who} is low on health, only {hearts} left", "",
                                say=self._choice(HEALTH_LINES).format(who=who, hearts=hearts),
                                priority=URGENT, canned=True))
        elif health >= HEALTH_OK:
            seen.health_armed = True

        seen.pos = await self._game.position(player)
        dimension = await self._game.dimension(player)
        steve_dim, steve_pos = self._steve
        seen.near = bool(seen.pos and steve_pos and dimension == steve_dim
                         and _distance(seen.pos, steve_pos) <= NEAR_STEVE)
        if (seen.near and seen.dimension and dimension != seen.dimension
                and dimension in ("the_nether", "the_end")):
            self._push(Reaction(player, f"{who} just went into {DIMENSION_NAMES[dimension]}",
                                "React in one short sentence with a safety tip for that place.", priority=CHEER))
        if dimension != seen.dimension:
            seen.biome = None  # a new dimension: the first biome there is a baseline, not news
        seen.dimension = dimension

        biome = await self._game.biome(player, seen.biome)
        if not biome:
            return
        if seen.biome is None:
            seen.named.setdefault(biome, now)
        elif (seen.near and biome != seen.biome and biome not in QUIET_BIOMES and now - seen.last_biome >= BIOME_GAP_S
              and now - seen.named.get(biome, float("-inf")) >= SAME_BIOME_S):
            seen.last_biome = seen.named[biome] = now
            self._push(Reaction(player, f"{who} just walked into a {biome.replace('_', ' ')} biome",
                                "Say something fun about that biome in one short sentence."))
        seen.biome = biome

    def _rain(self) -> None:
        now = self._clock()
        if now - self._last_rain < RAIN_GAP_S:
            return
        here = {p: s for p, s in self._players.items() if s.near and s.dimension == "overworld" and s.biome}
        snowy = [p for p, s in here.items() if s.biome in SNOWY_BIOMES]
        wet = [p for p, s in here.items() if s.biome not in SNOWY_BIOMES | DRY_BIOMES]
        if snowy:
            fact = f"It just started snowing where {' and '.join(self._call(p) for p in snowy)} {'is' if len(snowy) == 1 else 'are'}"
        elif wet:
            fact = "It just started raining"
        else:
            return
        self._last_rain = now
        self._push(Reaction(snowy[0] if len(snowy) == 1 else "", fact, "Say something fun about the weather in one short sentence."))

    async def _lookout(self, online: list[str]) -> None:
        """One `locate structure` per tick (they run on the server thread), round-robin over every
        player and structure, skipping ones already checked from about here."""
        pairs = [(p, s) for p in online if (seen := self._players.get(p)) and seen.pos and seen.near
                 for s in LOOKOUT.get(seen.dimension or "", [])]
        for i in range(len(pairs)):
            player, structure = pairs[(self._turn + i) % len(pairs)]
            seen = self._players[player]
            last = seen.checked.get(structure)
            if last and _flat_distance(last, seen.pos) < MOVED:
                continue
            self._turn = (self._turn + i + 1) % len(pairs)
            seen.checked[structure] = seen.pos
            started = time.monotonic()
            found = await self._game.locate_structure(player, structure)
            log.debug("locate %s for %s took %.0f ms", structure, player, (time.monotonic() - started) * 1000)
            if not found or found.distance > STRUCTURE_NEAR:
                return
            key = f"{seen.dimension}:{structure}:{found.x}:{found.z}"
            if key in self._seen:
                return
            near = [p for p, s in self._players.items() if s.near]
            if found.distance > ALREADY_THERE and self._passed_over(near, structure, found.x, found.z):
                return  # not marked as seen: it may be worth a word another day
            self._seen.add(key)
            self._save_seen()
            if found.distance <= ALREADY_THERE:
                return  # they're in it already: remembered, but not news
            dx, dz = found.x - seen.pos[0], found.z - seen.pos[2]
            name, who = NICE_NAMES.get(structure, structure.replace("_", " ")), self._call(player)
            danger = f" Warn them it has {DANGER[structure]}." if structure in DANGER else ""
            self._push(Reaction(player, f"There's a {name} about {found.distance} blocks {compass(dx, dz)} of {who}",
                                f"Point it out excitedly in one short sentence, with the direction.{danger}"))
            return

    # ---- choosing what to say ----

    def _push(self, reaction: Reaction) -> None:
        reaction.at = self._clock()
        log.info("reaction queued: %s", reaction.fact)
        self._queue.append(reaction)

    def _pick(self) -> list[Reaction]:
        now = self._clock()
        self._queue = [r for r in self._queue if now - r.at < STALE_S or r.priority == URGENT]
        self._queue.sort(key=lambda r: (r.priority, r.at))
        for reaction in self._queue:
            if reaction.priority > URGENT and (now - self._last < GAP_S or now - self._last_spoke() < QUIET_S):
                break  # sorted by priority, so nothing later can go either
            self._queue.remove(reaction)
            self._last = now
            return [reaction]
        return []

    def _near_in(self, dimension: str) -> bool:
        return any(s.near and s.dimension == dimension for s in self._players.values())

    def _load_seen(self) -> set[str]:
        try:
            return set(json.loads(self._seen_file.read_text())) if self._seen_file else set()
        except (OSError, ValueError):
            return set()

    def _save_seen(self) -> None:
        if not self._seen_file:
            return
        try:
            self._seen_file.parent.mkdir(parents=True, exist_ok=True)
            self._seen_file.write_text(json.dumps(sorted(self._seen)))
        except OSError:
            log.exception("could not save %s", self._seen_file)


def _distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return sum((i - j) ** 2 for i, j in zip(a, b)) ** 0.5


def _flat_distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5
