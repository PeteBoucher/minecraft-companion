"""Building (milestone 8): Steve builds from templates. The model only picks the template, its size and
the material; the body works out the blocks (following the ground, only into empty space) and places
them. Steve describes the build first and waits for a yes. Every block he places is remembered, so
"take that down" removes the last build and he picks the blocks back up.

For now: a wall or a bridge (1 wide, across water or a gap to the other side), from blocks Steve is carrying, then the storage chest, then ones he gathers. Blocks
from the storage chest go back into it when the build is taken down."""

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from .game import Game
from .quests import Event

log = logging.getLogger(__name__)

DEFAULT_DB = Path(__file__).parent.parent / "data" / "builds.sqlite"
SHAPES = ("wall", "bridge", "walled_bridge")  # bridge: 1 wide; walled_bridge: 3 wide, a wall block along each side
# What a player asks for -> the shape: "a bridge" has walls, "a plain bridge" is the 1-wide one.
ASKED_SHAPES = {"wall": "wall", "bridge": "walled_bridge", "plain_bridge": "bridge"}
WAY = re.compile(r"\b(north|south|east|west)\b", re.IGNORECASE)  # "a bridge to the north"
COMPASS = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
PLAIN_BRIDGE = re.compile(r"\b(plain|simple|basic|narrow|1[ -]wide|one[ -]wide|single|no walls|without walls)\b",
                          re.IGNORECASE)
# The wall block for each material (made one for one, at a stonecutter or 6 at a time at a crafting table).
WALLS = {"cobblestone": "cobblestone_wall", "stone_bricks": "stone_brick_wall", "bricks": "brick_wall",
         "sandstone": "sandstone_wall", "red_sandstone": "red_sandstone_wall", "mud_bricks": "mud_brick_wall",
         "tuff_bricks": "tuff_brick_wall", "cobbled_deepslate": "cobbled_deepslate_wall",
         "deepslate_bricks": "deepslate_brick_wall"}
TABLE_BATCH = 6  # wall blocks a crafting table makes at a time
MAX_LENGTH, MAX_HEIGHT = 32, 8  # the body's limits too: rows above 2 he builds from on top of the wall
PLAN_KEEPS_S = 300  # a described build waits this long for a yes
WAIT_FOR_BLOCKS_S = 20 * 60  # a build he said yes to waits this long for its blocks (gathered, given or dropped)
WOODS = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "pale_oak", "bamboo",
         "crimson", "warped")
# Full blocks he builds with: plain, sturdy, and nothing precious.
MATERIALS = {"cobblestone", "stone", "stone_bricks", "bricks", "dirt", "cobbled_deepslate", "deepslate_bricks",
             "sandstone", "red_sandstone", "mud_bricks", "tuff_bricks", "glass", *(f"{w}_planks" for w in WOODS)}
ALIASES = {"cobble": "cobblestone", "brick": "bricks", "stone brick": "stone_bricks", "deepslate": "cobbled_deepslate",
           "mud brick": "mud_bricks", "tuff brick": "tuff_bricks", "deepslate brick": "deepslate_bricks"}
PLANKS = {"wood", "wooden", "plank", "planks", "wood planks", "wooden planks"}
TELL = " Tell them in one short sentence."
# Steve's questions go out word for word after his reply: the 8B model turned "gather 8 and then build it?"
# into "build what I have now, then grab more", and a yes was taken for the other one.
ASKED = (" The exact question is posted right after your reply, so don't ask it yourself: say one short sentence "
         "about the plan. Nothing is built yet: don't talk as if it were.")
WHY = {  # why a build ended early
    "out_of_blocks": "he ran out of blocks",
    "need_tool": "his pickaxe broke, and by hand the blocks would break into nothing",
    "stopped": "he was called away",
    "stuck": "he couldn't reach the rest",
    "no_climb": "he had nothing to climb on for the top rows",
    "fell": "he fell off the end (he holds sneak at the edge, but it happens)",
    "hurt": "he got hurt and backed off to heal",
    "died": "he was knocked out",
    "error": "something went wrong",
}


# Why a tall wall came out shorter than asked (he builds its rows above 2 walking along its top).
CUT = {"steps": "after that the ground steps up or down too much for me to walk along the top",
       "in_the_way": "after that something's in the way"}

# A plain yes or no, right after Steve described a build ("finish it now" was read as "stay").
# Typos too ("yyes" went to the model, which did nothing: the wall waited for a yes it had had).
YES = re.compile(r"^\W*(y+e+s+|y+e+a+h*|ya+|yas+|yep|yup|sure|ok(ay)?|go ahead|go for it|go on|do it|build it|finish it|start|"
                 r"carry on|keep going)\b"
                 r"(?!.*\b(not|don'?t|first)\b)", re.IGNORECASE)
# "Gather the material you need first": the model once looked in his bag instead, and the wall was
# built with the 4 blocks he had.
GATHER_FIRST = re.compile(r"\b(gather|get|fetch|collect|mine|dig|find)\b.*\b(first|before)\b", re.IGNORECASE)
# Built now, as far as his blocks go, even when he's short.
NOW = re.compile(r"\b(what you('ve)? (have|got)|as far as|as much as|anyway|just build)\b", re.IGNORECASE)
NO = re.compile(r"^\W*(no|nope|nah|don'?t|never ?mind|cancel)\b", re.IGNORECASE)
# A new build asked for, not this one ("yes, build a bridge to the north" while a wall waits).
NEW_BUILD = re.compile(r"\b(build|make)( me| us)? (a|an|another)\b", re.IGNORECASE)
# What may follow a yes and still be just a yes ("yes please Steve", "ok go for it").
FILLER = {"please", "steve", "thanks", "thank", "you", "yes", "yeah", "yep", "ok", "okay", "sure", "go", "ahead",
          "for", "it", "do", "that", "that's", "thats", "fine", "good", "great", "cool", "perfect", "sounds",
          "now", "then", "and", "mate", "buddy", "alright", "right", "lets", "let's", "of", "course", "absolutely",
          "definitely", "on", "keep", "going"}


def _plain_yes(text: str) -> bool:
    """A yes, and nothing else asked: "ok come here Steve" is a command, not a yes to the build."""
    m = YES.match(text)
    if not m or NEW_BUILD.search(text):
        return False
    rest = text[m.end():]
    return all(w in FILLER for w in re.findall(r"[a-z']+", rest.lower())) or bool(ABOUT_BUILD.search(rest))


def answer(text: str) -> str | None:
    """confirm_build for a plain yes, build_now for "build what you have", cancel_build for a plain no,
    gather_for_build for "get the blocks first", None for anything else (left to the model)."""
    if NO.match(text):
        return "cancel_build"
    if NEW_BUILD.search(text):
        return None
    if GATHER_FIRST.search(text):
        return "gather_for_build"
    if NOW.search(text):
        return "build_now"
    return "confirm_build" if _plain_yes(text) else None


# "Get them from the storage chest" while a build waits: carry on with it (the model read it as "this is the
# storage chest").
FROM_CHEST = re.compile(r"\b(get|take|fetch|grab|use)\b.*\bchest\b", re.IGNORECASE)
NOT = re.compile(r"\b(not|don'?t|do not|never|no|without|leave)\b", re.IGNORECASE)
# While a build waits for blocks, only a yes that's about the build carries on with it (a stray "ok" mustn't).
ABOUT_BUILD = re.compile(r"\b(wall|bridge|build|carry on|finish|start|go on)\b", re.IGNORECASE)


def carry_on_answer(text: str) -> str | None:
    """While a build waits for blocks: confirm_build for "start the wall", gather_for_build for "get the
    blocks first", None for anything else (left to the model)."""
    if FROM_CHEST.search(text):  # "don't take anything from the chest" is no go-ahead
        return None if NOT.search(text) else "confirm_build"
    said = answer(text)
    if said == "gather_for_build":
        return said
    return "confirm_build" if said in ("confirm_build", "build_now") and ABOUT_BUILD.search(text) else None


def bridge_shape(said: str, shape: str) -> str:
    """The bridge they mean: a plain one if they said so (the model doesn't always pick plain_bridge)."""
    if shape in ("bridge", "plain_bridge"):
        return "plain_bridge" if PLAIN_BRIDGE.search(said) else shape
    return shape


def asked_way(said: str) -> str | None:
    """The way they said to build it ("a bridge to the north"), else None (the way they face)."""
    found = WAY.search(said)
    return found.group(1).lower() if found else None


def material(words: str, carrying: dict[str, int]) -> str | None:
    """The block they mean, in their words (cobble, oak planks, wood): one of MATERIALS, or None."""
    w = re.sub(r"\bblocks?\b", "", words.lower().replace("-", " ")).strip()
    w = ALIASES.get(w, w)
    if w in PLANKS:  # any planks: the kind he has most of
        have = sorted(((n, item) for item, n in carrying.items() if item.endswith("_planks")), reverse=True)
        return have[0][1] if have else "oak_planks"
    name = w.replace(" ", "_")
    for wood in WOODS:
        if name in (wood, f"{wood}_wood", f"{wood}_plank", f"{wood}_wooden"):
            return f"{wood}_planks"
    for candidate in (name, name.rstrip("s"), name + "s"):
        if candidate in MATERIALS:
            return candidate
    return None


@dataclass
class Plan:
    player: str
    item: str
    shape: str
    way: str
    length: int
    height: int
    cells: list[list[int]]
    at: float
    baseline: int = 0  # waiting for blocks: how many he had then (he carries on once he has more)
    fetched: int = 0  # building: how many he took from the storage chest for it
    ask: str = "build"  # the question it waits on: "build" it, or build what he has "now" (gathering fell short)
    wall_item: str = ""  # a walled bridge: the wall block along its sides
    station: str | None = None  # where he makes them: "stonecutter" or "crafting_table" (None: none nearby)
    whole: list[list[int]] | None = None  # all its cells, even once only the rest are left to build
    climb_take: int = 0  # a tall wall: dirt to take from the storage chest to climb on

    def describe(self) -> str:
        if self.shape == "bridge":
            return f"{self.item.replace('_', ' ')} bridge {self.length} long"
        if self.shape == "walled_bridge":
            return f"{self.item.replace('_', ' ')} bridge {self.length} long with walls"
        return f"{self.item.replace('_', ' ')} {self.shape} {self.length} long and {self.height} high"


@dataclass
class Built:
    id: int
    player: str
    item: str
    cells: list[list[int]]
    from_chest: int = 0  # how many of its blocks came from the storage chest (they go back when it's taken down)
    shape: str = "wall"


class BuildStore:
    """Every finished build, so it can be taken down again."""

    def __init__(self, path: Path | str = DEFAULT_DB):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("CREATE TABLE IF NOT EXISTS builds (id INTEGER PRIMARY KEY, player TEXT, item TEXT, "
                         "cells TEXT, at REAL)")
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(builds)")}
        if "from_chest" not in columns:
            self._db.execute("ALTER TABLE builds ADD COLUMN from_chest INTEGER NOT NULL DEFAULT 0")
        if "shape" not in columns:
            self._db.execute("ALTER TABLE builds ADD COLUMN shape TEXT NOT NULL DEFAULT 'wall'")
        self._db.commit()

    def add(self, player: str, item: str, cells: list[list[int]], from_chest: int = 0, shape: str = "wall") -> int:
        cur = self._db.execute("INSERT INTO builds (player, item, cells, at, from_chest, shape) VALUES (?, ?, ?, ?, ?, ?)",
                               (player, item, json.dumps(cells), time.time(), from_chest, shape))
        self._db.commit()
        return cur.lastrowid

    def last(self, player: str | None = None) -> Built | None:
        """The newest build: this player's if they have one, else anyone's."""
        for where, args in ((" WHERE player = ?", (player,)), ("", ())):
            if where and player is None:
                continue
            row = self._db.execute(f"SELECT id, player, item, cells, from_chest, shape FROM builds{where} "
                                   "ORDER BY id DESC LIMIT 1", args).fetchone()
            if row:
                return Built(row[0], row[1], row[2], json.loads(row[3]), row[4], row[5])
        return None

    def keep_only(self, build_id: int, cells: list[list[int]], from_chest: int) -> None:
        """Part of a build was taken down: the rest can still be."""
        self._db.execute("UPDATE builds SET cells = ?, from_chest = ? WHERE id = ?",
                         (json.dumps(cells), from_chest, build_id))
        self._db.commit()

    def remove(self, build_id: int) -> None:
        self._db.execute("DELETE FROM builds WHERE id = ?", (build_id,))
        self._db.commit()


class Body(Protocol):
    async def request(self, cmd: str, timeout: float = 5.0, **params) -> dict: ...


CLIMB_ON = ("scaffolding", "dirt", "cobblestone", "cobbled_deepslate", "stone", "gravel", "sand")  # as the body's


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


class Builds:
    def __init__(self, store: BuildStore, body: Body, game: Game, call: Callable[[str], str] = lambda n: n,
                 can_gather: Callable[[str], bool] = lambda item: False, clock: Callable[[], float] = time.monotonic,
                 storage: Callable[[], tuple[int, int, int] | None] = lambda: None,
                 errand_out: Callable[[], bool] = lambda: False):
        self._store, self._body, self._game, self._call = store, body, game, call
        self._can_gather, self._clock, self._storage = can_gather, clock, storage
        self._errand_out = errand_out  # he's out on an errand: a build waits for him
        self._pending: dict[str, Plan] = {}  # described, waiting for a yes, by player
        self._waiting: dict[str, Plan] = {}  # said yes to, waiting for its blocks, by player
        self.current: tuple[str, Plan | Built] | None = None  # ("build", plan) or ("undo", built)
        self._come_to: Callable[[str], Awaitable[dict]] | None = None
        self.settle_s = 0.5  # after taking from the chest, for the server's count to catch up

    def connect(self, come_to: Callable[[str], Awaitable[dict]]) -> None:
        """After a build he goes back to whoever asked for it."""
        self._come_to = come_to

    @property
    def busy(self) -> bool:
        return self.current is not None

    def waiting_for_yes(self, player: str) -> bool:
        plan = self._pending.get(player)
        return plan is not None and self._clock() - plan.at < PLAN_KEEPS_S

    async def plan(self, player: str, shape: str, length: int, height: int, words: str,
                   way: str | None = None) -> dict:
        """Works out the build in front of the player and how many blocks it takes. Builds nothing yet."""
        shape = ASKED_SHAPES.get(shape, shape)
        if shape not in SHAPES:
            return _fail(f"Steve can only build a wall or a bridge so far, not a {shape}")
        carrying: dict[str, int] = {}
        for slot in await self._game.bot_items():
            carrying[slot.item] = carrying.get(slot.item, 0) + slot.count
        item = material(words or "cobblestone", carrying)
        if item is None:
            return _fail(f"Steve doesn't build with {words!r}. He builds with plain blocks: cobblestone, stone, "
                         "stone bricks, bricks, dirt, sandstone, glass or any planks")
        name = item.replace("_", " ")
        wall_item = WALLS.get(item, "") if shape == "walled_bridge" else ""
        if shape == "walled_bridge" and not wall_item:
            return {"ok": False, "say": f"There's no wall block made of {name}, so I can't build a bridge with walls "
                                        f"from it. I can build a plain bridge from {name}, or one with walls from "
                                        "cobblestone, stone bricks, bricks or sandstone.",
                    "message": "no wall block of that material. The reason is posted right after your reply, so "
                               "react in one short sentence without repeating it"}
        length = max(1, min(int(length or 8), MAX_LENGTH))
        height = max(1, min(int(height or 2), MAX_HEIGHT))
        result = await self._body.request("plan_build", shape=shape, username=player, length=length, height=height,
                                          **({"way": way} if way in COMPASS else {}))
        if not result["ok"]:  # why not, word for word ("no gap ahead" came out as "step back from the edge")
            why = str(result.get("message", ""))
            return {**result, "say": f"I can't build a {shape.split('_')[-1]} here: {why}." if why else "",
                    "message": f"{why}. The reason is posted right after your reply, so react in one short "
                               "sentence without repeating it"}
        cells = result["cells"]
        if shape != "wall":  # as long as the gap is: the body measured it
            length, height = int(result.get("length") or len(cells)), 1
        else:  # a tall wall stops where he couldn't walk along its top
            length = int(result.get("length") or length)
        if wall_item:  # each cell's block: the deck's, or the wall block
            cells = [[x, y, z, wall_item if role == "wall" else item, role] for x, y, z, _, role in cells]
        plan = Plan(player, item, shape, result["way"], length, height, cells, self._clock(), wall_item=wall_item,
                    station=result.get("workstation"), whole=cells)
        if not cells:
            return _fail(f"there's no room for a {plan.describe()} running {plan.way} from "
                         f"{self._call(player)}: something is in the way all along")
        self._pending[player] = plan
        note = f"Steve worked out a {plan.describe()} running {plan.way} from {self._call(player)}: {len(cells)} blocks"
        if result.get("blocked"):
            note += f" ({result['blocked']} places already have something in them, so he leaves those as they are)"
        have, n = carrying.get(item, 0), self._need(plan, carrying.get(wall_item, 0))
        walls = self._walls(plan)
        to_make = max(0, walls - carrying.get(wall_item, 0))
        if to_make and not plan.station:
            del self._pending[player]
            return {"ok": False, "say": f"To make the {to_make} {wall_item.replace('_', ' ')}s for its sides I need a "
                                        "crafting table or a stonecutter near here. Put one down and ask me again, "
                                        "or ask for a plain bridge.",
                    "message": "he needs a crafting table or a stonecutter nearby to make the walls. That's posted "
                               "right after your reply, so react in one short sentence without repeating it"}
        in_chest = await self._in_chest(item) if n > have else 0  # his own blocks first, then the chest's
        take = max(0, min(n - have, in_chest))
        short = n - have - take
        ready = have + take
        mine = (f"I have {have}" if have else "I have none") + (f" and the storage chest has {in_chest}" if in_chest else "")
        note += f". {mine.replace('I have', 'He has', 1)} {name}"
        chest = f"take {take} from the storage chest, " if take else ""
        if short > 0 and self._can_gather(item):  # one question a yes answers ("build it or gather first?" got a yes)
            note += f", so he's {short} short and asks whether to {chest}gather {short} {name} and then build it"
            ask = f"That's {n} {name}. {mine}. Shall I {chest}gather {short} more{',' if take else ''} and then build it?"
            if ready:
                ask += f" (Or say 'build what you have' for {ready} blocks now.)"
        elif short > 0:
            note += f", so he's {short} short (he can't gather {name})"
            ask = (f"That's {n} {name}. {mine}. Shall I {chest}build {ready} now, and the rest when you give me "
                   f"{short} more?" if ready else f"That's {n} {name}. {mine}. Shall I build it once you give me some?")
        elif take:
            note += f", so he asks whether to take {take} from the storage chest and build it"
            ask = f"That's {n} {name}. {mine}. Shall I take {take} from the storage chest and build it?"
        else:
            ask = f"That's {n} {name}, and I have them. Shall I build it?"
        climb = int(result.get("climb") or 0)
        if climb:  # a tall wall: his pillar where it starts, of whatever he carries enough of
            # Blocks the wall itself takes aren't there to climb on too (a dirt wall's dirt was counted twice)
            spare = {k: v - (n if k == item else 0) for k, v in carrying.items()}
            on = next((b for b in CLIMB_ON if spare.get(b, 0) >= climb), None) or next(
                (b for b, v in spare.items() if b.endswith(("_log", "_stem")) and not b.startswith("stripped_") and v >= climb),
                None)
            have_dirt = max(0, spare.get("dirt", 0))
            chest_dirt = await self._in_chest("dirt") if on is None else 0
            if on is not None:
                climbing = f"I climb on {climb} {on.replace('_', ' ')} for the top rows and take it away after."
            elif have_dirt + chest_dirt >= climb:
                plan.climb_take = climb - have_dirt
                climbing = (f"I climb on {climb} dirt for the top rows ({plan.climb_take} from the storage chest) and "
                            "take it away after.")
            else:
                del self._pending[player]
                return {"ok": False, "say": f"For a wall {height} high I need {climb} blocks to climb on (dirt, stone, gravel, "
                                            f"logs or scaffolding), and I haven't enough of any. Give me some and ask again, or ask for "
                                            "a wall 2 high.",
                        "message": "he has nothing to climb on for the top rows. That's posted right after your "
                                   "reply, so react in one short sentence without repeating it"}
            ask = ask.replace("Shall I", f"{climbing} Shall I", 1)
            note += f" ({climbing.replace('I climb', 'he climbs')})"
        if cut := CUT.get(str(result.get("cut"))):  # shorter than asked: say so before they say yes
            ask = f"It can only be {length} long: {cut}. {ask}"
            note += f". It's only {length} long: {cut.replace('I ', 'he ')}"
        if shape != "wall":  # which way, plainly: he once built one behind them (they'd turned to face him)
            ask = f"A {plan.describe()}, running {plan.way} from you. {ask}"
        if wall_item:  # what the count is made of
            cost = n - (len(cells) - walls)
            parts = (f"{len(cells) - walls} for the deck and {cost} to make {to_make} "
                     f"{wall_item.replace('_', ' ')}s for the sides at the {plan.station.replace('_', ' ')}"
                     if to_make else f"{len(cells) - walls} for the deck (I have the {walls} walls already)")
            ask = ask.replace(f"That's {n} {name}", f"That's {n} {name}: {parts}", 1)
            note += f" ({parts.replace('I have', 'he has')})"
        # The question alone, word for word: with a reply of its own the model said "Wall's up"
        # before the question that asked whether to build it (playtest).
        return {"ok": True, "say": ask, "plain": True,
                "message": f"{note} (it can be taken down again afterwards). He builds nothing until they say yes."
                           f"{ASKED}"}

    async def confirm(self, player: str, now: bool = False) -> dict:
        """The player said yes to the build Steve described. Short of blocks he can gather, a yes means
        gather them first (-> "gather": (item, count) for an errand); `now`, he builds as far as they go.
        Either way the build waits for blocks it's short of and carries on when he has some."""
        if not self.waiting_for_yes(player):
            self._pending.pop(player, None)
            if self.waiting_for_blocks(player):
                return await self.carry_on(player)
            return _fail("there's no build waiting for a yes: they need to ask for one first (a wall or a bridge, "
                         "and what blocks)")
        plan = self._pending.pop(player)
        have, in_chest, need = await self._supply(plan)
        short = need - have - in_chest
        name = plan.item.replace("_", " ")
        if short > 0 and not now and plan.ask == "build" and self._can_gather(plan.item):
            return self._wait_for_blocks(plan, short, have, in_chest, need)
        if have + in_chest == 0:
            self._wait(plan, 0)
            return {"ok": True, "message": f"Steve has no {name}, so the {plan.describe()} waits: he builds it by "
                                           f"himself once he has some (given or dropped at his feet)"}
        self._waiting.pop(player, None)
        return await self._start(plan)

    async def gather_first(self, player: str) -> dict:
        """'Gather the blocks first' (said instead of a yes): what he's short of, to gather and keep."""
        pending, waiting = self._pending.pop(player, None), self._waiting.pop(player, None)
        plan = pending or waiting
        if plan is None:
            return _fail("there's no build waiting: they need to ask for one first")
        have, in_chest, need = await self._supply(plan)
        short = need - have - in_chest
        if short <= 0:
            return await self._start(plan)
        if not self._can_gather(plan.item):
            self._wait(plan, have)
            return _fail(f"Steve can't gather {plan.item.replace('_', ' ')}: the build waits until they give him "
                         f"{short} more")
        return self._wait_for_blocks(plan, short, have, in_chest, need)

    def _wait(self, plan: Plan, have: int) -> None:
        """The build waits for blocks; it carries on once he has more than `have`."""
        self._waiting[plan.player] = replace(plan, at=self._clock(), baseline=have, ask="build")

    def _wait_for_blocks(self, plan: Plan, short: int, have: int, in_chest: int = 0, need: int = 0) -> dict:
        self._wait(plan, have)
        chest = (f", takes {min(in_chest, (need or len(plan.cells)) - have)} from the storage chest" if in_chest else "")
        return {"ok": True, "gather": (plan.item, short),
                "message": f"Steve gathers {short} {plan.item.replace('_', ' ')} first{chest}; then he builds the "
                           f"{plan.describe()} by himself"}

    async def _start(self, plan: Plan) -> dict:
        """Builds it: with his own blocks, after taking what he's short of from the storage chest if it has
        any. Busy from the start, so the leash leaves him be while he fetches (it once pulled him back from
        the chest mid-withdrawal, and the wall was "done" with nothing placed)."""
        name = plan.item.replace("_", " ")
        if self._errand_out():  # not off to the chest mid-errand (the body refuses the build after)
            self._wait(plan, -1)  # carries on by itself once the errand is over
            return {"ok": True, "message": f"Steve is out on an errand; he builds the {plan.describe()} when he's "
                                           "back, by himself"}
        have, in_chest, need = await self._supply(plan)
        take = max(0, min(need - have, in_chest))
        self.current = ("build", plan)
        took = 0
        try:
            chest, hopped = self._storage(), False
            if take > 0 and chest is not None:
                took, hopped = await self._withdraw(chest, plan.item, take, have)
            if plan.climb_take and chest is not None:  # dirt to climb on, while he's at the chest
                _, hop = await self._withdraw(chest, "dirt", plan.climb_take, await self._carrying("dirt"))
                hopped = hopped or hop
                plan = replace(plan, climb_take=0)  # once: what he climbs on comes back to him
            if hopped:  # back to the build: a walk from a far chest is too long for the pathfinder
                await self._back_to(plan)
                await asyncio.sleep(1.5)
            if have + took == 0:
                self.current = None
                self._wait(plan, 0)
                return _fail(f"Steve has no {name} and the storage chest had none left: the {plan.describe()} waits "
                             "until someone gives him some")
            if plan.wall_item and (no_walls := await self._make_walls(plan, have + took, need)):
                self.current = None
                self._wait(plan, have + took)
                return no_walls
            result = await self._body.request("build", timeout=10.0, item=plan.item, cells=plan.cells,
                                              shape=plan.shape, **({"whole": plan.whole} if plan.whole else {}))
        except Exception:
            self.current = None
            raise
        if not result["ok"]:
            self.current = None
            self._wait(plan, have + took)  # kept, not lost: it carries on when he has more blocks
            return result
        self.current = ("build", replace(plan, fetched=took))
        fetched = f", with {took} {name} from the storage chest" if took else ""
        what, n, ready = plan.describe(), need, have + took
        short = f": {ready} {name} now, the other {n - ready} when I get them" if ready < n else ""
        # Routine news goes out word for word, without the model (it had the bridge "9 blocks strong"
        # before a block was down, and the blocks "back in your inventory").
        return {"ok": True, "message": f"Steve is building the {what} now{fetched}: {_counts(plan, ready)}",
                "say": f"Starting the {what} now{short}.", "plain": True}

    async def _back_to(self, plan: Plan) -> None:
        """Back from a far storage chest: onto the bank a bridge starts from (next to its first block he
        once landed down in the hollow), or beside a wall's first block."""
        x, y, z = (plan.whole or plan.cells)[0][:3]  # a bridge's first deck block, even carrying on
        if plan.shape != "wall" and plan.way in COMPASS:
            dx, dz = COMPASS[plan.way]
            await self._game.teleport_bot_onto(x - dx, y, z - dz)
        else:
            await self._game.teleport_bot_near(x, y, z)

    def _walls(self, plan: Plan) -> int:
        return sum(1 for c in plan.cells if len(c) > 4 and c[4] == "wall")

    def _need(self, plan: Plan, walls_have: int) -> int:
        """How many of its material the build takes: a block for each cell, and for the walls he still has
        to make, what they're made from (a crafting table makes them 6 at a time)."""
        walls = self._walls(plan)
        to_make = max(0, walls - walls_have)
        cost = -(-to_make // TABLE_BATCH) * TABLE_BATCH if plan.station == "crafting_table" else to_make
        return len(plan.cells) - walls + cost

    def _walls_to_make(self, plan: Plan, material: int, need: int, walls_have: int) -> int:
        """All the walls he's short of, or with fewer blocks than it takes, the walls' share (none when
        that share is too small for the crafting table's batch of 6)."""
        to_make = max(0, self._walls(plan) - walls_have)
        if material < need:
            to_make = min(to_make, material * self._walls(plan) // max(1, len(plan.cells)))
        if plan.station == "crafting_table" and min(material, to_make) and material < TABLE_BATCH:
            return 0
        return to_make

    async def _make_walls(self, plan: Plan, material: int, need: int) -> dict | None:
        """Makes the wall blocks he's short of, before building: all of them, or with fewer blocks than it
        takes, the walls' share. None when he has them; else why not (no table or stonecutter: he asks)."""
        walls_have = await self._carrying(plan.wall_item)
        to_make = self._walls_to_make(plan, material, need, walls_have)
        if to_make <= 0:
            return None
        made = await self._body.request("make", timeout=120.0, item=plan.wall_item, count=to_make,
                                        **{"from": plan.item})
        log.info("build: making %s %s: %s", to_make, plan.wall_item, made.get("message"))
        if made["ok"] or walls_have:
            return None
        walls = plan.wall_item.replace("_", " ")
        if made.get("reason") == "no_table":
            return {"ok": False, "message": f"Steve needs a crafting table or a stonecutter near the bridge to make "
                                            f"the {walls}s; the bridge waits until they put one down and say carry on",
                    "say": f"I need a crafting table or a stonecutter near here to make the {walls}s. Put one down "
                           "and say 'carry on'."}
        return _fail(f"Steve couldn't make the {walls}s: {made.get('message', '')}; the bridge waits")

    async def _withdraw(self, chest: tuple[int, int, int], item: str, count: int, had: int) -> tuple[int, bool]:
        """Take `count` from the storage chest, counted by the server, not the body: the body once
        "took 11" that the server never handed over (hopped back before it had). One more try if none
        came. -> (how many he really got, whether he hopped)."""
        hopped = False
        for _ in range(2):
            _, hop = await self._at_chest(chest, "withdraw", item=item, count=count)
            hopped = hopped or hop
            await asyncio.sleep(self.settle_s)
            got = await self._carrying(item) - had
            if got > 0:
                return got, hopped
            log.info("build: took no %s from the storage chest%s", item, ", trying again" if not _ else "")
        return 0, hopped

    async def _at_chest(self, chest: tuple[int, int, int], cmd: str, **params) -> tuple[int, bool]:
        """Withdraw from or deposit into the storage chest; too far to walk, he hops over first, like
        errands do. -> (how many moved, whether he hopped)."""
        x, y, z = chest
        hopped = False
        result = await self._body.request(cmd, timeout=45.0, x=x, y=y, z=z, **params)
        if not result["ok"] and result.get("reason") == "far":
            await self._game.teleport_bot_near(x, y, z)
            await asyncio.sleep(1.5)  # let the bot's client load the area
            hopped = True
            result = await self._body.request(cmd, timeout=45.0, x=x, y=y, z=z, **params)
        if cmd == "withdraw":
            return int(result.get("took") or 0), hopped
        return int((result.get("stored") or {}).get(params["items"][0], 0)), hopped

    async def _in_chest(self, item: str) -> int:
        """How many of `item` the storage chest has (0 without one)."""
        chest = self._storage()
        if chest is None:
            return 0
        return ((await self._game.container_items(*chest)) or {}).get(item, 0)

    async def _supply(self, plan: Plan) -> tuple[int, int, int]:
        """(his own, the storage chest's, how many it takes) of its material; the chest is only looked in if
        he's short. Wall blocks he already carries count towards a walled bridge."""
        have = await self._carrying(plan.item)
        need = self._need(plan, await self._carrying(plan.wall_item) if plan.wall_item else 0)
        return have, (await self._in_chest(plan.item) if have < need else 0), need

    async def gathered(self, player: str, summary: str, called_back: bool = False) -> list[Event]:
        """His errand for a build's blocks is over (`summary`: what he gathered, or why none). Enough: he
        builds it (unless he was called back: then he asks). Some: he asks whether to build those now.
        None: the build waits for blocks. He keeps the blocks either way.
        (A gather that found no stone used to start the wall with the blocks he already had, unannounced.)"""
        plan = self._waiting.get(player)
        news = f"Steve went to gather blocks for {self._call(player)}'s build: he {summary}"
        if plan is None:
            return [Event(player, "build", f"{news}, and keeps them to build with.{TELL}")]
        (have, in_chest, n), name = await self._supply(plan), plan.item.replace("_", " ")
        ready = have + in_chest
        with_chest = " (with the storage chest's)" if in_chest else ""
        if ready >= n and called_back:
            self._wait(plan, have)
            self._pending[player] = replace(plan, at=self._clock(), baseline=have, ask="now")
            return [Event(player, "build", f"{news}. He keeps the {name} for the {plan.describe()}, which needs "
                                           f"{n}, and asks whether to build it now.{ASKED}",
                          say=f"I have all {n} {name} for the {plan.shape.split('_')[-1]}{with_chest}. Shall I build it now?")]
        if ready >= n:
            del self._waiting[player]
            started = await self._start(plan)
            if started["ok"]:
                return [Event(player, "build", f"{news}. {started['message']}. Say what he gathered; the exact "
                                               "start of the build is posted right after your reply.",
                              say=started["say"])]
            self._wait(plan, 0)
            return [Event(player, "build", f"{news}, but he couldn't start the {plan.describe()}: "
                                           f"{started['message']}.{TELL}")]
        if ready == 0:
            self._wait(plan, 0)
            return [Event(player, "build", f"{news}. He has no {name}, so the {plan.describe()} waits until someone "
                                           f"gives him some (handed over or dropped at his feet).{TELL}")]
        self._wait(plan, have)
        self._pending[player] = replace(plan, at=self._clock(), baseline=have, ask="now")
        return [Event(player, "build", f"{news}. He has {ready} of the {n} {name} the {plan.describe()} "
                                       f"needs{with_chest}, and asks whether to build those now.{ASKED}",
                      say=f"I have {ready} of the {n} {name}{with_chest}. Shall I build those {ready} now, and the "
                          f"rest when I get {n - ready} more?")]

    async def _carrying(self, item: str) -> int:
        return sum(s.count for s in await self._game.bot_items() if s.item == item)

    async def tick(self) -> list[Event]:
        """A build waiting for blocks carries on once he has some: gathered, given, or dropped at his feet
        (cobblestone dropped "for the wall" went nowhere: the wall had been forgotten)."""
        if self.busy:
            return []
        for player, plan in list(self._waiting.items()):
            if self._clock() - plan.at > WAIT_FOR_BLOCKS_S:
                del self._waiting[player]
            elif (have := await self._carrying(plan.item)) > plan.baseline and await self._game.check_player(player):
                del self._waiting[player]
                if (asked := self._pending.get(player)) and asked.ask == "now":
                    del self._pending[player]  # more blocks answered the question
                result = await self._start(plan)
                if not result["ok"]:
                    self._wait(plan, have)
                    return [Event(player, "build", f"Steve has more {plan.item.replace('_', ' ')} now, so he went "
                                                   f"to carry on with the {plan.describe()} but couldn't: "
                                                   f"{result['message']}.{TELL}")]
                # Not announced: the line when he stops or finishes says it (two lines 6 s apart was chatter).
                log.info("build: %s", result["message"])
                return []
        return []

    def status(self) -> str | None:
        """What's happening with builds, for "how's that wall coming?" (the model, knowing only that he
        was on no errand, said the wall was finished when it was waiting for a yes)."""
        parts = []
        if self.current is not None:
            kind, job = self.current
            what = job.describe() if kind == "build" else f"{job.item.replace('_', ' ')} {job.shape.split('_')[-1]}"
            parts.append(f"Steve is {'building' if kind == 'build' else 'taking down'} the {what} right now")
        for player, plan in self._pending.items():
            if self.waiting_for_yes(player):
                parts.append(f"the {plan.describe()} for {self._call(player)} is only planned: nothing is built, it "
                             "waits for them to say yes")
        for player, plan in self._waiting.items():
            if self.waiting_for_blocks(player) and player not in self._pending:
                parts.append(f"the {plan.describe()} for {self._call(player)} waits for blocks (or 'carry on')")
        return "; ".join(parts) or None

    def lost(self) -> None:
        """The body restarted mid-job (it forgets what it was doing): a build goes back to waiting and
        starts again by itself (he skips what's already there); taking one down is dropped (it can be
        asked for again). Without this he counted as busy for ever."""
        if self.current is None:
            return
        kind, job = self.current
        self.current = None
        if kind == "build":
            self._wait(replace(job, cells=job.whole or job.cells), -1)
        log.info("build: the body restarted during a %s; %s", kind, "it starts again" if kind == "build" else "dropped")

    def waiting_for_blocks(self, player: str) -> bool:
        plan = self._waiting.get(player)
        return plan is not None and self._clock() - plan.at <= WAIT_FOR_BLOCKS_S

    async def carry_on(self, player: str) -> dict:
        """'Start the wall' / 'carry on' while a build waits for blocks: he builds what he has now, or, with
        none, goes to gather them. ("ok start the wall" once planned a new, smaller wall instead.)"""
        plan = self._waiting.pop(player, None)
        if plan is None:
            return _fail("there's no build waiting: they need to ask for one first (a wall or a bridge, and what "
                         "blocks)")
        self._pending.pop(player, None)
        (have, in_chest, n), name = await self._supply(plan), plan.item.replace("_", " ")
        if have or in_chest:
            return await self._start(plan)
        if self._can_gather(plan.item):
            return self._wait_for_blocks(plan, n, 0)
        self._wait(plan, 0)
        return {"ok": True, "message": f"Steve has no {name}, so the {plan.describe()} still waits: he builds it "
                                       f"by himself once someone gives him some"}

    async def cancel(self, player: str) -> dict:
        asked = self._pending.pop(player, None)
        if asked is not None and asked.ask == "now":  # "no, don't build those yet": it keeps waiting
            plan = self._waiting.get(player, asked)
            have, in_chest, need = await self._supply(plan)
            return {"ok": True, "message": f"Steve doesn't build yet: the {plan.describe()} waits for "
                                           f"{max(1, need - have - in_chest)} more {plan.item.replace('_', ' ')} "
                                           "(given or dropped at his feet)"}
        if asked is None and self._waiting.pop(player, None) is None:
            return _fail("there was no build waiting")
        self._waiting.pop(player, None)
        return {"ok": True, "message": "Steve won't build it"}

    async def undo(self, player: str) -> dict:
        """Take down the last build (the speaker's, or else anyone's)."""
        built = self._store.last(player)
        if built is None:
            return _fail("Steve hasn't built anything to take down")
        result = await self._body.request("unbuild", timeout=10.0, item=built.item, cells=built.cells,
                                          shape=built.shape)
        if not result["ok"]:
            return result
        self.current = ("undo", built)
        back = (f", then putting the {built.from_chest} that came from the storage chest back"
                if built.from_chest and self._storage() is not None else "")
        return {"ok": True, "message": f"Steve is taking down the {built.item.replace('_', ' ')} he built, "
                                       f"{len(built.cells)} blocks, and picking them up{back}",
                "say": f"Taking down the {built.item.replace('_', ' ')} {built.shape.split('_')[-1]}: {len(built.cells)} blocks."
                       + ("" if (uses := result.get("uses")) is None or uses >= len(built.cells)
                          else " I've no pickaxe that can break it, so give me one to finish it." if uses == 0
                          else f" My pickaxe has about {uses} uses left, so give me another to finish it."),
                "plain": True}

    async def on_body(self, event: dict) -> list[Event]:
        """The body says a build (or taking one down) is over."""
        if event.get("type") != "build_done" or self.current is None:
            return []
        kind, job = self.current
        self.current = None
        reason = str(event.get("reason", ""))
        if kind == "undo":
            removed = event.get("removed") or []
            name = job.item.replace("_", " ")
            picked = min(len(removed), int(event.get("picked", len(removed))))
            # Of the material that came from the chest (walls he picked up stay with him: they were made, not taken).
            picked_item = int((event.get("picked_by") or {}).get(job.item, picked))
            returned = 0
            if reason == "done" and picked and job.from_chest and (chest := self._storage()) is not None:
                self.current = kind, job  # busy while he puts them back
                try:  # the blocks that came from the storage chest go back into it
                    n = min(job.from_chest, picked_item)
                    returned, hopped = await self._at_chest(chest, "deposit", items=[job.item], limit={job.item: n})
                finally:
                    self.current = None
                if hopped and self._come_to and await self._game.check_player(job.player):
                    await self._come_to(job.player)
            note = f"Steve took down {len(removed)} {name} and picked them up"
            if picked < len(removed):  # off a bridge: into the water or the drop
                note = (f"Steve took down {len(removed)} {name} and picked up {picked}; the other "
                        f"{len(removed) - picked} fell where he couldn't get them")
            if reason == "done":
                self._store.remove(job.id)
                if event.get("left"):
                    note += f"; {event['left']} of them had been changed since, so he left those"
                if returned:
                    note += f"; he put {returned} back in the storage chest, where they came from"
                elif job.from_chest and picked:
                    note += f"; he couldn't put the {name} from the storage chest back, so he's keeping them"
            else:  # the rest can still come down later
                self._store.keep_only(job.id, [c for c in job.cells if c not in removed],
                                      max(0, job.from_chest - returned))
                note += f", then stopped because {WHY.get(reason, reason)}; the rest is still standing"
            if reason == "need_tool":  # word for word: what to do about it
                standing = len(job.cells) - len(removed)
                return [Event(job.player, "build", note + "." + TELL, plain=True,
                              say=f"My pickaxe broke with {standing} still standing. Give me another pickaxe and "
                                  "say 'take it down' to finish.")]
            if reason != "done":
                return [Event(job.player, "build", note + "." + TELL)]
            line = (f"Took down {len(removed)} {name} and picked them all up" if picked == len(removed) else
                    f"Took down {len(removed)} {name} and picked up {picked}; the other {len(removed) - picked} "
                    "fell where I couldn't get them")
            if event.get("left"):
                line += f". {event['left']} had been changed since, so I left those"
            if returned:
                line += f". {returned} went back in the storage chest"
            return [Event(job.player, "build", note + "." + TELL, say=line + ".", plain=True)]
        placed = event.get("placed") or []
        if placed:  # at most as many from the chest as he placed
            self._store.add(job.player, job.item, placed, min(job.fetched, len(placed)), job.shape)
        refill, remake = 0, False
        if reason in ("out_of_blocks", "fell"):  # the rest waits: for blocks, or for "carry on"
            rest = [c for c in job.cells if c not in placed]
            refill = await self._in_chest(job.item) if reason == "out_of_blocks" else 0
            # Out of wall blocks with some of the deck's left: he makes more and carries on. Only if he can
            # make some, and not after a pass that placed nothing (that restarted forever, 0 placed each time).
            if reason == "out_of_blocks" and not refill and job.wall_item and placed:
                rest_plan = replace(job, cells=rest)
                material = await self._carrying(job.item)
                need = self._need(rest_plan, walls := await self._carrying(job.wall_item))
                remake = self._walls_to_make(rest_plan, material, need, walls) > 0
            # They said yes to the storage chest's blocks: with more in it, he goes back for them by himself.
            self._wait(replace(job, cells=rest), -1 if refill or remake else await self._carrying(job.item))
        what, name = job.describe(), job.item.replace("_", " ")
        if reason == "done":
            note = f"Steve finished the {what}: {len(placed)} blocks"
        else:
            note = f"Steve stopped building the {what} after {len(placed)} blocks because {WHY.get(reason, reason)}"
        if reason == "out_of_blocks" and remake:
            note += f"; he makes more {job.wall_item.replace('_', ' ')}s from his {name} and carries on"
        elif reason == "out_of_blocks" and refill:
            note += f"; he goes back to the storage chest for more {name} and carries on"
        elif reason == "out_of_blocks":
            note += f"; he carries on by himself once he has more {name} (given or dropped at his feet)"
        elif reason == "fell":
            note += "; the rest waits until they say 'carry on'"
        if placed:
            note += ". He can take it down again if they ask"
        if reason != "stopped" and self._come_to and await self._game.check_player(job.player):
            await self._come_to(job.player)
        # Stops that need them to do something get the facts word for word ("bridge is half-done" was
        # said with nothing placed).
        left = len(job.cells) - len(placed)
        status = {"out_of_blocks": (f"I'm getting {left} more {name} from the storage chest." if refill
                                    else f"I'm making more {job.wall_item.replace('_', ' ')}s and carrying on."
                                    if remake else f"I'll finish it when I get {left} more {name}."),
                  "fell": "I fell off the end: say 'carry on' and I'll finish it.",
                  "stuck": f"I couldn't reach the last {left}."}.get(reason)
        if status:
            return [Event(job.player, "build", f"{note}. The exact numbers are posted right after your reply, so "
                                               "react in one short sentence without numbers.",
                          say=f"{what[0].upper()}{what[1:]}: {len(placed)} of {len(job.cells)} placed. {status}")]
        if reason == "done":
            return [Event(job.player, "build", f"{note}.{TELL}", say=f"Done: the {what}, {len(placed)} blocks.",
                          plain=True)]
        return [Event(job.player, "build", f"{note}.{TELL}")]


def _counts(plan: Plan, have: int) -> str:
    """How much of a build he can place now ("12 of its 20 blocks with what he has, the other 8 when he has them")."""
    n = len(plan.cells)
    if have >= n:
        return f"{n} blocks"
    return f"{have} of its {n} blocks with what he has, the other {n - have} when he has them"
