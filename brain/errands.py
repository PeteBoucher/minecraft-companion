"""Errands: a player sends Steve off on his own to gather something ("Steve, get me 20 sand"),
and he brings it back or puts it in the storage chest. Errands queue (one at a time, in order),
and Steve has one daily limit per item, shared by everyone, that shrinks with how rare it is.

The body does the walking and digging. Here we check what he may gather (knowledge/gather.yaml),
whether he has the tool for it, remember the storage chest, and finish the job when the body
says it's over: hand the items to the player, or store them."""

import asyncio
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

import yaml

from .game import Game
from .quests import Event

log = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).parent / "knowledge" / "gather.yaml"
DEFAULT_DB = Path(__file__).parent.parent / "data" / "errands.sqlite"
NEVER = {"diamond", "emerald", "diamond_ore", "emerald_ore", "deepslate_diamond_ore", "deepslate_emerald_ore",
         "diamond_block", "emerald_block"}  # players find these themselves
MAX_COUNT = 64  # one stack per errand
DAILY_LIMIT = {"common": 256, "uncommon": 64, "rare": 16}  # per item per day, for everyone together
MAX_QUEUE = 8
CRAFTABLE = ("stone", "wooden")  # tool materials Steve makes himself at a crafting table, best first
WOOD_FOR_A_TOOL = 3  # logs: enough planks and sticks for any wooden or stone tool
# What he builds a pillar of to climb a tall tree, as the body chooses (logs too, of a wood not gathered)
CLIMB_BLOCKS = ("scaffolding", "dirt", "cobblestone", "cobbled_deepslate", "stone", "gravel", "sand")
TORCHES_FOR_A_CAVE = 4
# The level each ore is best found at: where his mine's staircase goes down to (milestone 9).
MINE_RESUMES = {"hurt", "full", "died", "stopped", "no_chest"}  # a mine stopped for these waits for "carry on"
ORE_LEVEL = {"coal": 40, "raw_copper": 48, "raw_iron": 16, "lapis_lazuli": 0, "raw_gold": -16, "redstone": -58}
MINE_WHY = {
    "water": "he came to water and didn't dig into it (it would flood his stairs)",
    "lava": "he came to lava and didn't dig into it",
    "cave": "he broke through into a cave, so he stopped there",
    "drop": "there was a hole in front of him (a cave or a drop he could fall down)",
    "built": "he came to something built under the ground (an old mineshaft or dungeon) and left it alone",
    "stuck": "he couldn't step down onto the next step (something in the way he couldn't get past)",
    "unloaded": "the ground ahead wasn't loaded",
    "too_far": "the staircase got as long as he'll dig one (160 steps)",
    "far": "he couldn't find his way back to his mine",
    "blocked_mine": "the way down his old mine was blocked (filled in, or something in the way)",
    "refused": "the server kept putting the blocks back: he isn't allowed to break blocks there",
    "no_chest": ("his pockets filled up with the stone he dug and he has no chest to build a store room in his mine "
                 "with: give him two chests to keep and say carry on"),
    "no_room": "his pockets filled up with stone and there was no safe spot beside his mine to dig a store room in",
    "store_full": "the chests in his mine room are full of stone",
    "lost_branch": "he couldn't get back out of a side tunnel to his corridor",
    "dead_end": "his mine can't go any further (its corridor ends at a cave, water or lava) and its side tunnels are all dug",
    "spawn": ("his mine reached the spawn area (16 blocks around the world spawn), where the server doesn't let him "
              "break blocks"),
}  # he won't go into caves for ore with fewer: he lights the way (left wall going in)
ERRAND_MAX_S = 600  # he comes back with what he has after 10 minutes
MINE_MAX_S = 1200  # a mine takes longer: walking down a long one and 8 side tunnels went past 10 minutes
BODY_BUSY_RETRY_S = 10  # the body was busy with its own job (a crater): the queue tries again this often
WAIT_FOR_TOOL_S = 300  # an errand he couldn't start for want of a tool starts by itself if he's given one this soon
STORAGE_ZONE = 8  # blocks around the storage chest Steve never digs
NEAR_ENOUGH = 6  # blocks: close enough to hand things over
WALK_BACK_S = 30  # how long to wait for him to walk over before handing things over anyway
# Mining level of each tool material: a stone pickaxe mines what a wooden one does, and iron.
TIER = {"wooden": 0, "golden": 0, "stone": 1, "copper": 1, "iron": 2, "diamond": 3, "netherite": 4}
WHY = {
    "none_left": "he couldn't find any more nearby",  # see NONE_LEFT for why, by how he gathers it
    "need_tool": "he hasn't got the right tool",
    "hurt": "he got hurt and came away to heal",
    "full": "his pockets are full (a player can ask for their stuff back to make room)",
    "died": "he was knocked out (he keeps his things)",
    "error": "something went wrong",
    "night": "night fell, so he came home before the monsters came out (sent out at night, he would have carried on)",
    "dark": "he ran out of torches in a dark cave, so he came back out (he lights the way as he goes)",
}
NONE_LEFT = {  # what "none left" means for each way of gathering, so players know where to take him
    "surface": "there's none left on the surface within about 48 blocks (he only takes the top layer, never digs pits)",
    "face": ("there's no bare cliff or hillside within about 48 blocks (he only takes stone from faces open to the "
             "sky, never from caves, pits or under the ground): take him somewhere with a bare cliff"),
    "tree": ("there are no more trees he can fell within about 48 blocks (trees too tall to reach from the ground "
             "he climbs on a pillar of dirt or scaffolding beside the trunk, but not ones over about 40 high)"),
    "cave": ("there's no ore he can see and walk to within about 48 blocks (he only takes ore showing in a cave, ravine "
             "or cliff, at most 24 blocks below where he set off, and never digs tunnels to it). He can't go looking "
             "for a cave by himself: if they want ore, they can take him to one and ask again"),
}


@dataclass(frozen=True)
class Gatherable:
    item: str
    blocks: tuple[str, ...]
    tool: str | None  # pickaxe, shovel, axe
    tier: str
    rarity: str
    how: str = "surface"  # surface: the top layer; face: the sides of cliffs and hills; tree: whole trees; cave: ore he can see
    items: tuple[str, ...] = ()  # what counts towards the errand (any kind of log); default just the item

    @property
    def counts(self) -> tuple[str, ...]:
        return self.items or (self.item,)

    @property
    def name(self) -> str:
        return self.item.replace("_", " ")

    @property
    def limit_key(self) -> str:
        """What the daily limit counts against: all wood shares one ('logs' and 'oak logs' alike)."""
        return "logs" if self.how == "tree" else self.item

    @property
    def daily_limit(self) -> int:
        return DAILY_LIMIT[self.rarity]

    def tool_name(self) -> str:
        return f"a {self.tool}" + ("" if self.tier == "wooden" else f" ({self.tier} or better)")

    def can_use(self, item_id: str) -> bool:
        """Is this one of Steve's items a tool that does the job?"""
        if self.tool is None:
            return True
        material, _, kind = item_id.partition("_")
        return kind == self.tool and TIER.get(material, -1) >= TIER[self.tier]


class GatherBook:
    def __init__(self, items: dict[str, dict]):
        self.items: dict[str, Gatherable] = {}
        self._aliases: dict[str, str] = {}
        for key, entry in items.items():
            if key in NEVER or set(entry["blocks"]) & NEVER:
                raise ValueError(f"{key}: diamonds and emeralds can't be gathered by Steve")
            tier = entry.get("tier", "wooden")
            assert tier in TIER, f"{key}: unknown tier {tier}"
            assert entry.get("rarity", "common") in DAILY_LIMIT, f"{key}: unknown rarity {entry.get('rarity')}"
            how = entry.get("how", "surface")
            assert how in ("surface", "face", "tree", "cave"), f"{key}: unknown way to dig {how}"
            self.items[key] = Gatherable(key, tuple(entry["blocks"]), entry.get("tool"), tier,
                                         entry.get("rarity", "common"), how, tuple(entry.get("items") or ()))
            for name in [key, key.replace("_", " "), *(entry.get("names") or [])]:
                self._aliases[name.lower()] = key

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "GatherBook":
        return cls(yaml.safe_load(path.read_text())["items"])

    def find(self, name: str) -> Gatherable | None:
        """The item a player means: 'sand', 'Sand', 'cobble', 'clay', 'blocks of dirt'..."""
        key = re.sub(r"[^a-z ]+", " ", name.lower().replace("_", " ")).strip()
        key = re.sub(r"^(some|any|the|blocks? of|pieces? of)\s+", "", key)
        for candidate in (key, key.removesuffix("s"), key.removesuffix("es")):
            if candidate in self._aliases:
                return self.items[self._aliases[candidate]]
        return None

    def names(self) -> list[str]:
        return sorted(g.name for g in self.items.values())


@dataclass(frozen=True)
class Request:
    """An errand as a player asked for it: who for, what (a gather.yaml key), how many, and where it goes."""
    player: str
    item: str
    count: int
    deliver: str = "me"  # "me" (hand it to the player), "chest" (the storage chest) or "build" (he keeps it to build with)
    mine: bool = False  # dig his own mine for it (milestone 9), not just take what shows in caves
    here: bool = False  # a new mine here, not back to his own mine for that level

    def __post_init__(self):
        object.__setattr__(self, "deliver", self.deliver if self.deliver in ("chest", "build") else "me")


@dataclass(frozen=True)
class Queued:
    id: int
    request: Request


TIME_JUMP = 1000  # the time of day set back by more than this (ticks) is a new day: not '/time set day' at dawn


class ErrandStore:
    """The storage chest, the errand queue and what Steve gathered each day, kept between restarts."""

    def __init__(self, path: Path | str = DEFAULT_DB):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS storage (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                x INTEGER NOT NULL, y INTEGER NOT NULL, z INTEGER NOT NULL,
                set_by TEXT NOT NULL,
                set_at REAL NOT NULL
            )""")
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player TEXT NOT NULL, item TEXT NOT NULL, count INTEGER NOT NULL, deliver TEXT NOT NULL,
                added REAL NOT NULL
            )""")
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS gathered (
                day TEXT NOT NULL, key TEXT NOT NULL, count INTEGER NOT NULL,
                PRIMARY KEY (day, key)
            )""")
        self._db.execute("CREATE TABLE IF NOT EXISTS flags (name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        if "mine" not in {row[1] for row in self._db.execute("PRAGMA table_info(queue)")}:
            self._db.execute("ALTER TABLE queue ADD COLUMN mine INTEGER NOT NULL DEFAULT 0")
        self._db.commit()

    def storage(self) -> tuple[int, int, int] | None:
        row = self._db.execute("SELECT x, y, z FROM storage WHERE id = 1").fetchone()
        return tuple(row) if row else None

    def set_storage(self, x: int, y: int, z: int, player: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO storage (id, x, y, z, set_by, set_at) VALUES (1, ?, ?, ?, ?, ?)",
                         (x, y, z, player, time.time()))
        self._db.commit()

    # ---- the queue ----

    def queue(self) -> list[Queued]:
        rows = self._db.execute("SELECT id, player, item, count, deliver, mine FROM queue ORDER BY id").fetchall()
        return [Queued(row[0], Request(*row[1:5], mine=bool(row[5]), here=row[5] == 2)) for row in rows]

    def enqueue(self, r: Request, first: bool = False) -> int:
        """Adds to the end (or the front: one that was next and has to wait a moment); returns its place
        in the queue (1 is next)."""
        if first:
            self._db.execute("INSERT INTO queue (id, player, item, count, deliver, added, mine) "
                             "VALUES ((SELECT COALESCE(MIN(id), 1) - 1 FROM queue), ?, ?, ?, ?, ?, ?)",
                             (r.player, r.item, r.count, r.deliver, time.time(), int(r.mine) + int(r.mine and r.here)))
            self._db.commit()
            return 1
        self._db.execute("INSERT INTO queue (player, item, count, deliver, added, mine) VALUES (?, ?, ?, ?, ?, ?)",
                         (r.player, r.item, r.count, r.deliver, time.time(), int(r.mine) + int(r.mine and r.here)))
        self._db.commit()
        return len(self.queue())

    def dequeue(self, queued_id: int) -> None:
        self._db.execute("DELETE FROM queue WHERE id = ?", (queued_id,))
        self._db.commit()

    def clear_queue(self) -> int:
        n = self._db.execute("DELETE FROM queue").rowcount
        self._db.commit()
        return n

    @property
    def paused(self) -> bool:
        row = self._db.execute("SELECT value FROM flags WHERE name = 'paused'").fetchone()
        return bool(row and row[0])

    @paused.setter
    def paused(self, value: bool) -> None:
        self._db.execute("INSERT OR REPLACE INTO flags (name, value) VALUES ('paused', ?)", (int(value),))
        self._db.commit()

    def flag(self, name: str) -> int | None:
        row = self._db.execute("SELECT value FROM flags WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def set_flag(self, name: str, value: int) -> None:
        self._db.execute("INSERT OR REPLACE INTO flags (name, value) VALUES (?, ?)", (name, int(value)))
        self._db.commit()

    # ---- daily limits ----

    def next_day(self, day: int, time_of_day: int | None) -> int:
        """The day his limits count towards, from the game's day count and time of day. Only ever forward:
        '/time set day' puts the game's day count back to 0 (and on day 0 again, only the time of day
        jumps back), so the game's own count alone could stay on one day for good."""
        n, seen, then = self.flag("day_n"), self.flag("day_seen"), self.flag("day_time")
        if n is None or seen is None:
            n = day  # the first time: the game's own day (the counts kept so far are under it)
        elif day > seen:
            n += day - seen
        elif day < seen or (time_of_day is not None and then is not None and time_of_day < then - TIME_JUMP):
            n += 1  # the time set back: morning again, a new day
        self.set_flag("day_n", n)
        self.set_flag("day_seen", day)
        if time_of_day is not None:
            self.set_flag("day_time", time_of_day)
        return n

    def gathered(self, day: str, key: str) -> int:
        row = self._db.execute("SELECT count FROM gathered WHERE day = ? AND key = ?", (day, key)).fetchone()
        return row[0] if row else 0

    def add_gathered(self, day: str, key: str, count: int) -> None:
        self._db.execute("INSERT INTO gathered (day, key, count) VALUES (?, ?, ?) "
                         "ON CONFLICT (day, key) DO UPDATE SET count = count + excluded.count", (day, key, count))
        self._db.commit()


class Body(Protocol):
    async def request(self, cmd: str, timeout: float = 5.0, **params) -> dict: ...


@dataclass
class Errand:
    player: str  # who asked
    what: Gatherable
    count: int
    deliver: str  # "me" or "chest"
    started: float
    bring_to: str | None = None  # called back: hand what he has to this player
    staying: bool = False  # told to stop and stay: he keeps what he has until someone asks
    timed_out: bool = False
    day: str = ""  # the day it counts towards the daily limit
    then: Request | None = None  # wood for a tool: he keeps it, makes the tool, then does this errand
    mine: bool = False  # his own mine (a staircase down), not ore he can see


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


class Errands:
    def __init__(self, book: GatherBook, store: ErrandStore, body: Body, game: Game,
                 call: Callable[[str], str] = lambda n: n, clock: Callable[[], float] = time.monotonic,
                 today: Callable[[], str] | None = None):
        self._book, self._store, self._body, self._game, self._call, self._clock = book, store, body, game, call, clock
        self._fixed_today = today  # tests: a fixed day
        self._day = ""  # the Minecraft day, from the body (see _refresh_day)
        self.current: Errand | None = None
        self._finishing = False  # handing over the last errand's haul: the next one waits for that
        self._needs_tool: tuple[Request, float] | None = None  # an errand waiting for a gift of a tool, and since when
        self._climb_need = 0  # ...or for this many dirt or scaffolding to climb a tall tree on
        self._joined = True  # the body is in the world: after a restart, not until it has spawned
        self._body_busy_until = 0.0  # the body was busy with its own job (a crater): try the queue again then
        self._table: dict | None = None  # the crafting table he last used: {x, y, z}
        self._come_to: Callable[[str], Awaitable[dict]] | None = None
        self._give_back: Callable[..., Awaitable[dict]] | None = None
        self._for_build: Callable[[str, str, bool], Awaitable[list[Event]]] | None = None

    def connect(self, come_to: Callable[[str], Awaitable[dict]], give_back: Callable[..., Awaitable[dict]],
                keep: Callable[[list[str]], None] = lambda items: None) -> None:
        """Steve's own moves, hand-overs and what he keeps live in the Toolbox, which also starts errands."""
        self._come_to, self._give_back, self._keep = come_to, give_back, keep

    def build_with(self, gathered: Callable[[str, str, bool], Awaitable[list[Event]]]) -> None:
        """The end of an errand for a build's blocks goes to the build (player, what he gathered or why none,
        whether he was called back). He keeps the blocks even when called back: called back mid-gather, he
        once handed over the wall's 21 blocks with the 4 he'd gathered."""
        self._for_build = gathered

    def storage_chest(self) -> tuple[int, int, int] | None:
        """Where the storage chest is, if someone has shown Steve one."""
        return self._store.storage()

    @property
    def busy(self) -> bool:
        return self.current is not None or self._finishing

    @property
    def has_work(self) -> bool:
        return self.busy or bool(self._store.queue())

    def _today(self) -> str:
        """The day his daily limits count towards: the Minecraft day (decided 2026-12-17: they reset each
        sunrise in the game, not at midnight), or the real date until the body has said which day it is."""
        if self._fixed_today:
            return self._fixed_today()
        return self._day or time.strftime("%Y-%m-%d")

    async def _refresh_day(self) -> None:
        if self._fixed_today:
            return
        try:
            world = await self._body.request("world", timeout=2.0)
        except Exception:  # the body isn't there: keep the last one
            return
        day, now = world.get("day"), world.get("time")
        if isinstance(day, int):
            self._day = f"minecraft-day-{self._store.next_day(day, now if isinstance(now, int) else None)}"

    def left_today(self, what: Gatherable, leaving: set[int] = frozenset()) -> int:
        """How many more of this Steve may gather today, after what he's already out for or promised
        (less the waiting errands in `leaving`: the ones a new request takes over)."""
        key = what.limit_key
        waiting = [q.request for q in self._store.queue() if q.id not in leaving]
        if self.current:
            if self.current.what.limit_key == key:
                promised = self.current.count
            else:
                promised = 0
            if self.current.then:
                waiting.append(self.current.then)
        else:
            promised = 0
        promised += sum(r.count for r in waiting if (g := self._book.find(r.item)) and g.limit_key == key)
        return max(0, what.daily_limit - self._store.gathered(self._today(), key) - promised)

    def _limit_note(self, what: Gatherable, count: int, left: int, trimmed: bool) -> str:
        name = "logs of any wood" if what.limit_key == "logs" else what.name
        if trimmed:
            return f"Only {count}, because that's all that's left of today's limit ({what.daily_limit} {name} a day)"
        if left == 0:
            return f"That's all the {name} he'll gather today ({what.daily_limit} a day being the limit)"
        return f"After this he can gather {left} more {name} today, {what.daily_limit} a day being the limit"

    async def start(self, player: str, item: str, count: int, deliver: str, mine: bool = False,
                    here: bool = False) -> dict:
        """A player asks for an errand: it joins the end of the queue if he's busy, otherwise he sets off
        now. (Idle with a paused queue, a new request still goes now: the player asking is right there.)"""
        await self._refresh_day()
        what = self._book.find(item)
        if what is None:
            if any(word in item.lower() for word in ("diamond", "emerald")):
                return _fail("diamonds and emeralds are treasure players find themselves: Steve never gathers those")
            return _fail(f"Steve can't gather {item!r} yet. He can gather: {', '.join(self._book.names())}")
        if mine and what.item not in ORE_LEVEL:
            return _fail(f"Steve only digs a mine for ore ({', '.join(self._book.items[k].name for k in ORE_LEVEL)}); "
                         f"for {what.name} he can just gather it")
        asked = int(count or 0) or 16
        count = max(1, min(asked, MAX_COUNT))
        stack = f"One stack ({MAX_COUNT}) per errand. " if asked > MAX_COUNT else ""
        # Free, he sets off now: the same player's waiting errand for it (a mine stopped for chests) is this
        # one again, so its promise doesn't count twice against the limit (playtest: redstone refused, none found)
        # Only the same thing (a mine for a mine, the same item): "get me birch logs" isn't the oak waiting.
        going_now = not self.busy and not (self._store.queue() and self._clock() < self._body_busy_until)
        again = [q for q in self._store.queue() if going_now and q.request.player == player
                 and q.request.item == what.item and q.request.mine == mine]
        left = self.left_today(what, leaving={q.id for q in again})
        if left <= 0:
            return _fail(f"Steve has gathered all the {what.name} he will today ({what.daily_limit} a day for everyone "
                         f"together, {what.rarity} as it is). He can do more once the sun comes up again in the game")
        trimmed = count > left
        count = min(count, left)
        if deliver == "chest" and self._store.storage() is None:
            return _fail("there's no storage chest yet: someone has to look at a chest and say 'Steve, this is the "
                         "storage chest' first (or he can bring it to them instead)")
        # The limit only when it's close: "he can gather 43 more after this" came out as "off for 43 more coal"
        close = trimmed or left - count < count
        limit = stack + (self._limit_note(what, count, left - count, trimmed) if close else "")
        request = Request(player, what.item, count, deliver, mine=mine, here=here)
        # The body busy with its own job (a crater) and one already waiting for it: behind that one
        if self.busy or (self._store.queue() and self._clock() < self._body_busy_until):
            if len(self._store.queue()) >= MAX_QUEUE:
                return _fail(f"Steve already has {MAX_QUEUE} errands waiting: ask again when he's done some")
            place = self._store.enqueue(request)
            doing = (f"the {self.current.what.name} for {self._call(self.current.player)}" if self.current
                     else "handing over his last errand")
            tool = ""
            if what.tool and not await self._has_tool(what):
                tool = (f" He'll need {what.tool_name()} for it: he'll make one at a crafting table if there's one "
                        "near, or someone can give him one.")
            return {"ok": True, "message": f"Steve keeps going with {doing} first. {count} {what.name} for "
                                           f"{self._call(player)} is number {place} in his queue: he starts it by "
                                           f"himself after that, not now.{tool} {limit}".rstrip()}
        result = await self._set_off(request, what)
        if result["ok"] and again:
            for q in again:
                self._store.dequeue(q.id)
            # Asked for fewer than was waiting: the rest still waits (as much of it as today's limit allows).
            if (rest := min(sum(q.request.count for q in again) - count, left - count)) > 0:
                self._store.enqueue(replace(again[0].request, count=rest), first=True)
        if result["ok"] and limit:
            result["message"] += f". {limit}"
        return result

    async def _torches(self) -> int:
        return sum(s.count for s in await self._game.bot_items() if s.item == "torch")

    async def _has_tool(self, what: Gatherable) -> bool:
        return not what.tool or any(what.can_use(s.item) for s in await self._game.bot_items())

    async def _set_off(self, r: Request, what: Gatherable) -> dict:
        """Starts an errand, first making the tool it needs if he hasn't got one: at a crafting table
        near him, from what he carries, or from wood he chops for it first. Caves need torches too."""
        if (what.how == "cave" or r.mine) and (torches := await self._torches()) < TORCHES_FOR_A_CAVE:
            self._needs_tool = (r, self._clock())  # torches given to him start it
            return _fail(f"to look for {what.name} {'in his mine' if r.mine else 'in caves'} Steve needs some torches (at least {TORCHES_FOR_A_CAVE}; "
                         f"he has {torches}): he lights the way, on the left wall going in, so they point the way out. "
                         f"Ask {self._call(r.player)} to give him some to keep")
        if await self._has_tool(what):
            return await self._begin(r, what)
        made = await self._make_tool(what)
        if made["ok"]:
            result = await self._begin(r, what)
            if result["ok"]:
                result["message"] = f"Steve {made['message']} first. {result['message']}"
            return result
        if made.get("reason") == "missing" and what.tier == "wooden":  # wood is all a wooden tool takes
            wood = self._book.find("logs")
            if wood and self.left_today(wood) >= WOOD_FOR_A_TOOL:
                return await self._begin(Request(r.player, wood.item, WOOD_FOR_A_TOOL), wood, then=r)
        self._needs_tool = (r, self._clock())
        why = ("there's no crafting table near him to make one" if made.get("reason") == "no_table"
               else "he can't make one himself")
        return _fail(f"to gather {what.name} Steve needs {what.tool_name()}, and he hasn't got one ({why}). Ask "
                     f"{self._call(r.player)} to throw him one (and say it's for him to keep)"
                     + (", or to put a crafting table near him" if made.get("reason") == "no_table" else ""))

    async def _make_tool(self, what: Gatherable, back_to_table: bool = False) -> dict:
        """Crafts the best tool for this he can at the crafting table nearest him. Back from chopping
        wood for it, he goes back to the table he found before (hopping over if it's far)."""
        items = [f"{m}_{what.tool}" for m in CRAFTABLE if TIER[m] >= TIER[what.tier]]
        if not what.tool or not items:
            return {"ok": False, "reason": "cant", "message": "he can't make that tool"}
        table = self._table if back_to_table else None
        if table:
            result = await self._request_near("craft", (table["x"], table["y"], table["z"]), timeout=90.0, items=items)
        else:
            result = await self._body.request("craft", timeout=90.0, items=items)
        if not result["ok"] and result.get("reason") == "no_table" and table:
            result = await self._body.request("craft", timeout=90.0, items=items)  # that one's gone: the nearest
        if result.get("reason") == "no_table":
            self._table = None
        elif result.get("table"):
            self._table = {k: int(result["table"][k]) for k in ("x", "y", "z")}
        log.info("crafting %s: %s", items, result.get("message"))
        return result

    async def _begin(self, r: Request, what: Gatherable, then: Request | None = None) -> dict:
        """Sends the body off on an errand that has passed all the checks."""
        protect = []
        if (chest := self._store.storage()) is not None:
            protect.append({"x": chest[0], "y": chest[1], "z": chest[2], "r": STORAGE_ZONE})
        # Set before asking the body: it can finish (nothing to dig, no room) before it even answers.
        self.current = Errand(r.player, what, r.count, r.deliver, self._clock(), day=self._today(), then=then,
                              mine=r.mine)
        if r.mine:  # back to his own mine for that level, or a new one the way the player looks
            result = await self._body.request("mine", item=what.item, items=list(what.counts), y=ORE_LEVEL[what.item],
                                              count=r.count, protect=protect, username=r.player, here=r.here,
                                              timeout=20.0)
        else:
            result = await self._body.request("gather", item=what.item, items=list(what.counts),
                                              blocks=list(what.blocks), count=r.count, how=what.how, protect=protect)
        if not result["ok"]:
            if self.current and self.current.what is what:
                self.current = None
            if result.get("reason") == "busy" and not then:  # filling a creeper crater: the body's own job
                self._store.enqueue(r, first=True)  # still next
                self._body_busy_until = self._clock() + BODY_BUSY_RETRY_S
                return {"ok": True, "queued": True,
                        "message": f"Steve is {result['message'].removeprefix('already ')} first; the "
                                   f"{self._describe(r)} waits in his queue and he starts it by himself after that"}
            return _fail(f"Steve couldn't set off: {result['message']}")
        log.info("errand: %s%s", r, f" then {then}" if then else "")
        if then:
            later = self._book.find(then.item)
            return {"ok": True, "message": f"Steve hasn't got {later.tool_name()} for the {later.name}, so he's off to "
                                           f"chop {r.count} logs to make one at the crafting table; then he'll gather "
                                           f"{then.count} {later.name} for {self._call(then.player)}. He's left "
                                           f"{self._call(r.player)}'s side for now"}
        if r.mine and result.get("old"):
            return {"ok": True, "message": f"Steve is going back to his own mine for {what.name} ({result['message']}) "
                                           f"to carry on digging it at y {ORE_LEVEL[what.item]}. He's left "
                                           f"{self._call(r.player)}'s side for now"}
        if r.mine:
            return {"ok": True, "message": f"Steve is digging a mine for {what.name}: a staircase down to y "
                                           f"{ORE_LEVEL[what.item]}, where it's best found, lighting it with torches. "
                                           f"The stairs stay for anyone to use. He's left {self._call(r.player)}'s "
                                           "side for now"}
        where = {"chest": "put them in the storage chest",
                 "build": f"come back and build with them for {self._call(r.player)}"}.get(
            r.deliver, f"bring them back to {self._call(r.player)}")
        return {"ok": True, "message": f"Steve is heading off on his own to gather {r.count} {what.name}, then he'll "
                                       f"{where}. He's left {self._call(r.player)}'s side for now"}

    async def got_tool(self) -> dict | None:
        """Steve was just given something. If an errand was waiting for a tool and now he has one,
        he sets off on it. Returns that start's result, or None if nothing was waiting."""
        waiting, self._needs_tool, self._climb_need = self._needs_tool, None, 0
        if waiting is None or self._clock() - waiting[1] > WAIT_FOR_TOOL_S:
            return None
        r = waiting[0]
        if await self._game.check_player(r.player) is None:
            return None
        result = await self.start(r.player, r.item, r.count, r.deliver, mine=r.mine, here=r.here)
        if not result["ok"]:
            self._needs_tool = None  # still not the right tool: don't keep retrying on every gift
            return None
        return result

    async def recall(self, player: str) -> None:
        """Called back ('Steve, come here'): the body drops the errand when it gets the move, and
        Steve hands over whatever he gathered so far to this player (blocks for a build he keeps). The
        queue waits."""
        if self.current:
            self.current.bring_to = player
            self._pause_queue()

    def lost(self) -> None:
        """The body restarted: the errand it was on is gone, with no word about how it ended (the brain went
        on thinking he was out, and a new request waited in the queue behind it). What he gathered he keeps."""
        if self.current:
            log.info("errand lost in a body restart: %s for %s", self.current.what.item, self.current.player)
            self.current = None
        self._joined = False

    def spawned(self) -> None:
        """The body is in the world again. Before this the next errand mustn't start: with the world not
        loaded yet, he saw no trees at all and came straight back with none (playtest)."""
        self._joined = True

    def halt(self) -> None:
        """Told to stop or stay: the body drops the errand and Steve stays where he is. The queue waits,
        and so does an errand waiting for torches or a tool: he doesn't set off when he picks them up."""
        if self.current:
            self.current.staying = True
        self._pause_queue()

    def _pause_queue(self) -> None:
        if self._store.queue() or self._needs_tool:
            self._store.paused = True

    def carry_on(self) -> dict:
        """'Steve, carry on': the queue goes again (the next errand starts on the next tick)."""
        waiting = self._store.queue()
        self._store.paused = False
        if not waiting and self._needs_tool:
            return {"ok": True, "message": f"Steve goes back to {self._describe(self._needs_tool[0])} once he "
                                           "has what it needs"}
        if not waiting:
            return {"ok": True, "message": "Steve has no errands waiting"}
        return {"ok": True, "message": f"Steve carries on with his errands: {len(waiting)} waiting, next "
                                       f"{self._describe(waiting[0].request)}"}

    def forget(self) -> dict:
        """'Steve, forget the errands': the queue is emptied. The errand he's on carries on."""
        n = self._store.clear_queue()
        self._store.paused = False
        if not n:
            return {"ok": True, "message": "Steve had no errands waiting"}
        return {"ok": True, "message": f"Steve forgot the {n} errand{'s' if n > 1 else ''} waiting in his queue"
                                       + (" (he's finishing the one he's on)" if self.current else "")}

    def _describe(self, r: Request) -> str:
        what = self._book.find(r.item)
        return f"{r.count} {what.name if what else r.item} for {self._call(r.player)}"

    def status(self) -> dict:
        e, waiting = self.current, self._store.queue()
        if e is None:
            parts = ["Steve isn't on an errand"]
        else:
            minutes = round((self._clock() - e.started) / 60)
            parts = [f"Steve is gathering {e.count} {e.what.name} for {self._call(e.player)} ({minutes} min so far)"]
            if e.then and (later := self._book.find(e.then.item)):
                parts[0] += (f": wood to make {later.tool_name()} at the crafting table, for {e.then.count} "
                             f"{later.name} after")
        if waiting:
            listed = ", then ".join(self._describe(q.request) for q in waiting)
            parts.append(f"waiting in his queue: {listed}"
                         + (" (paused until someone says 'carry on')" if self._store.paused else ""))
        return {"ok": True, "message": "; ".join(parts)}

    async def set_storage(self, player: str) -> dict:
        result = await self._body.request("look_target", username=player)
        if not result["ok"]:
            return _fail(f"{result['message']}: stand next to the chest and look at it")
        b = result["block"]
        self._store.set_storage(int(b["x"]), int(b["y"]), int(b["z"]), player)
        log.info("storage chest set by %s at %s %s %s", player, b["x"], b["y"], b["z"])
        return {"ok": True, "message": f"that {b['name'].replace('_', ' ')} is now the storage chest: errands can "
                                       "end there, and Steve never digs near it"}

    async def tick(self) -> list[Event]:
        """Too long out: he stops and comes back with what he has. Free: he goes back to an errand
        that was waiting for torches or a tool once he has them, else starts the next errand."""
        e = self.current
        if e and not e.timed_out and self._clock() - e.started > (MINE_MAX_S if e.mine else ERRAND_MAX_S):
            e.timed_out = True
            log.info("errand took too long; stopping")
            await self._body.request("stop_work")
        if not self._joined or self._clock() < self._body_busy_until:
            return []
        if (resumed := await self._resume_when_ready()) is not None:
            return [resumed]
        return await self._next()

    async def _resume_when_ready(self) -> Event | None:
        """Dropped at his feet rather than handed over with a word, torches or a tool never reach
        got_tool: so while an errand waits for them, he checks what he carries."""
        if self.busy or self._store.paused or self._needs_tool is None \
                or self._clock() - self._needs_tool[1] > WAIT_FOR_TOOL_S:
            return None
        r = self._needs_tool[0]
        what = self._book.find(r.item)
        if what is None or (what.how == "cave" and await self._torches() < TORCHES_FOR_A_CAVE) \
                or not await self._has_tool(what):
            return None
        items = await self._game.bot_items()
        climb_on = {b for b in {s.item for s in items} if b in CLIMB_BLOCKS or (
            b.endswith(("_log", "_stem")) and not b.startswith("stripped_") and b not in what.counts)}
        if self._climb_need and not any(sum(s.count for s in items if s.item == block) >= self._climb_need
                                        for block in climb_on):
            return None
        self._keep(sorted({s.item for s in items if s.item == "torch" or (what.tool and what.can_use(s.item))
                           or (self._climb_need and s.item in climb_on)}))
        result = await self.got_tool()
        if result is None:
            return None
        return Event(r.player, "errand", f"Steve picked up what he was waiting for, so he's off again: "
                                         f"{result['message']}. Tell them in one short sentence.")

    async def _next(self) -> list[Event]:
        """The next errand in the queue, if he's free and it isn't paused. One that can't start
        any more (no tool, today's limit used up) is dropped, and its player told why."""
        events: list[Event] = []
        while not self.busy and not self._store.paused and (waiting := self._store.queue()):
            self._store.dequeue(waiting[0].id)
            r = waiting[0].request
            what = self._book.find(r.item)
            if what is None:
                continue
            if await self._game.check_player(r.player) is None and r.deliver == "me":
                log.info("dropping queued errand for %s: offline", r.player)
                continue
            result = await self._start_within_limit(r, what)
            log.info("queued errand for %s: %s", r.player, result["message"])
            if result.get("queued"):  # the body's still busy with its own job: back in the queue, said already
                break
            if result["ok"]:
                events.append(Event(r.player, "errand", f"Steve starts the next errand in his queue: "
                                                        f"{result['message']}. Tell them in one short sentence."))
            else:
                events.append(Event(r.player, "errand", f"Steve couldn't do {self._call(r.player)}'s queued errand "
                                                        f"({self._describe(r)}): {result['message']}. "
                                                        "Tell them in one short sentence."))
        return events

    async def _start_within_limit(self, r: Request, what: Gatherable, tool_made: bool = False) -> dict:
        """Starts an errand that was promised earlier, trimmed to what today's limit still allows."""
        await self._refresh_day()
        count = min(r.count, self.left_today(what))
        if count <= 0:
            return _fail(f"he's gathered all the {what.name} he will today")
        r = replace(r, count=count)
        return await (self._begin(r, what) if tool_made else self._set_off(r, what))

    async def on_body(self, event: dict) -> list[Event]:
        """The body's errand events. Progress is only logged; the end of an errand is delivered."""
        e = self.current
        if event.get("type") != "errand_done" or e is None:
            return []
        self.current = None
        self._finishing = True
        try:
            events = await self._finish(e, event)
        finally:
            self._finishing = False
        if (waiting := self._store.queue()) and events:
            then = (" They wait until someone says 'carry on'" if self._store.paused
                    else " He starts the next one by himself")
            listed = ", then ".join(self._describe(q.request) for q in waiting)
            last = events[-1]
            events[-1] = replace(last, message=last.message.replace(" Tell them in one short sentence.", "")
                                 + f" Still in his queue: {listed}.{then}. Tell them in one or two short sentences.")
        if events and (needs := self._needs(e, str(event.get("reason", "")))):  # the model once left the pickaxe out
            events[-1] = replace(events[-1], message=events[-1].message + f" Be sure to say he needs {needs} to carry on.")
        return events

    def _needs(self, e: Errand, reason: str) -> str:
        """What he has to be given before he can go on with this errand, if that's why it stopped."""
        if reason == "need_tool":
            return e.what.tool_name() if e.what.tool else "a better tool"
        return {"dark": "some torches", "no_chest": "two chests"}.get(reason, "")

    async def _finish(self, e: Errand, event: dict) -> list[Event]:
        got, reason = int(event.get("got", 0)), str(event.get("reason", ""))
        if got:
            self._store.add_gathered(e.day or self._today(), e.what.limit_key, got)
        extra = self._found_in_mine(e, event)  # other ore from his own mine: counted too, and handed over
        items = e.what.counts + tuple(i for i in extra if i not in e.what.counts)
        if e.then:
            return await self._after_wood(e, got, reason)
        if reason == "stopped" and e.timed_out:
            why = "it was taking too long"
        elif reason == "stopped":
            why = "he was told to stop" if e.staying else "he was called back"
        elif reason == "none_left":
            why = NONE_LEFT[e.what.how]
        else:
            why = WHY.get(reason, "")
        if reason == "need_tool":
            why = f"{event.get('block', 'that').replace('_', ' ')} needs {e.what.tool_name() if e.what.tool else 'a better tool'}"
        if reason == "none_left" and (climb := int(event.get("climb_need") or 0)) and got < e.count:
            self._needs_tool, self._climb_need = (Request(e.player, e.what.item, e.count - got, e.deliver, mine=e.mine),
                                                  self._clock()), climb
            why = (f"the only trees left near him are too tall to reach from the ground. To fell one he needs {climb} "
                   f"blocks to build a pillar beside it (dirt, stone, gravel, logs of another wood or scaffolding), "
                   f"which he takes away again. Given that to keep "
                   f"(handed over or dropped at his feet), he goes back for the other {e.count - got} by himself")
        if reason in ("dark", "need_tool") and got < e.count:  # given what he lacks, he goes back for the rest
            self._needs_tool = (Request(e.player, e.what.item, e.count - got, e.deliver, mine=e.mine), self._clock())
            lacks = "some torches" if reason == "dark" else (e.what.tool_name() if e.what.tool else "a better tool")
            why += (f". Given {lacks} to keep (handed over or dropped at his feet), he goes back for the other "
                    f"{e.count - got} by himself")
        summary = (f"gathered all {got} {e.what.name}" if reason == "done"
                   else f"found none because {why}" if got == 0 and reason == "none_left"
                   else f"stopped after {got} of {e.count} {e.what.name} because {why}")
        if e.mine:
            summary = self._mine_summary(e, event, got, reason, why, extra)
            if reason in MINE_RESUMES and got < e.count:  # it waits in his queue: "carry on" sends him back down
                self._store.enqueue(Request(e.player, e.what.item, e.count - got, e.deliver, mine=True), first=True)
                self._store.paused = True
                summary += (f". His mine waits in his queue: when they say 'carry on' he goes back down it for the "
                            f"other {e.count - got}")
        if e.what.how == "tree":
            summary += self._trees(event)
        if e.deliver == "build" and self._for_build:
            return await self._for_build(e.player, summary, bool(e.bring_to or e.staying))
        if got == 0 and not extra:
            say = ("Tell them in one short sentence, saying how deep he got and why he stopped (the reason given "
                   "here, not a made-up one)." if e.mine
                   else "Tell them in one short sentence.")
            back = await self._rejoin(e.player)  # not left standing where the errand ended (a zombie got him at his mine at dusk)
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary}, so he has "
                                              f"nothing to hand over{back}. {say}")]
        if e.staying:
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and is staying "
                                              f"put with the {e.what.name}; anyone can ask him for it. "
                                              "Tell them in one short sentence.")]
        if e.deliver == "build" and not e.bring_to:
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and keeps "
                                              "them to build with.")]
        to = e.bring_to or e.player
        if e.deliver == "chest" and not e.bring_to:
            stored = await self._store_in_chest(items)
            if stored["ok"] and not stored.get("left"):
                return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and "
                                                  f"{stored['message']}. Tell them in one short sentence.")]
            summary += (f" and {stored['message']}" if stored["ok"]
                        else f" (he couldn't use the storage chest: {stored['message']})")
        handed = await self._hand_over(to, items)
        return [Event(to, "errand", f"Steve's errand for {self._call(e.player)}: he {summary}. {handed}. "
                                    "Tell them in one short sentence.")]

    def _mine_summary(self, e: Errand, event: dict, got: int, reason: str, why: str, extra: dict[str, int]) -> str:
        steps, depth, tunnel = int(event.get("steps") or 0), event.get("depth"), int(event.get("tunnel") or 0)
        sealed, level, name = int(event.get("sealed") or 0), ORE_LEVEL[e.what.item], e.what.name
        walked = int(event.get("walked") or 0)
        dug = (f"dug a staircase {steps} steps down to y {depth}" if steps
               else f"went back down his mine to y {depth}" if walked else "didn't dig any of his staircase")
        if walked and steps:
            dug = f"went back down his mine and {dug}"
        if tunnel:
            dug += f" and a tunnel {tunnel} blocks long along the bottom"
        branches = int(event.get("branches") or 0)
        if branches:
            dug += f", digging {branches} side tunnels off it on three levels to find ore"
        if sealed:
            dug += f", sealing {sealed} openings (water, lava or caves) with stone as he went"
        if reason == "done":
            said = f"{dug}, and found all {got} {name}"
        elif reason == "tunnel_end":
            said = (f"{dug}, as much as he digs in one go (he carries on from there next time), and found {got} "
                    f"of the {e.count} {name}")
        else:
            block = str(event.get("block") or "something").replace("_", " ")
            if reason == "blocked":
                why = f"a {block} was in the way (he only digs through natural stone and earth)"
            elif reason == "treasure":
                why = (f"he uncovered {block} and his pickaxe can't take it (it would be lost), so he left it for a "
                       "player to dig with an iron pickaxe or better: it's at the bottom of his mine")
            else:
                why = MINE_WHY.get(reason) or why or reason
            where = "in the tunnel" if depth is not None and int(depth) <= level else f"short of y {level}"
            said = f"{dug}, stopping {where} because {why}. He found {got} {name}"
        if extra:
            said += ", and also " + ", ".join(f"{n} {self._item_name(item)}" for item, n in extra.items())
        if event.get("ended"):
            said += ". That mine can't go any further, so next time he'll start a new one"
        said += (". He came back up out of the mine" if event.get("out", True)
                  else ". He couldn't find his way back up and is still down in his mine")
        stored = sum(int(n) for n in (event.get("stored") or {}).values())
        if event.get("room") == "built":
            said += ". When his pockets filled he dug a room beside his mine with chests in it, for the stone he digs"
        if stored:
            said += (f". He put {stored} blocks of stone and earth in the chests in his mine room (they stay there, for "
                     f"anyone who needs stone)")
        return said

    def _item_name(self, item: str) -> str:
        what = self._book.find(item)
        return what.name if what else item.replace("_", " ")

    def _found_in_mine(self, e: Errand, event: dict) -> dict[str, int]:
        """Ore of other kinds he found in his mine (decision 5): each counts against its own daily limit.
        Diamonds and emeralds have none: players find those, but one in his own tunnel he brings back."""
        if not e.mine or not isinstance(event.get("found"), dict):
            return {}
        extra = {}
        for item, n in event["found"].items():
            if item == e.what.item or not str(n).isdigit() or int(n) <= 0:
                continue
            extra[str(item)] = int(n)
            if (what := self._book.find(str(item))) is not None:
                self._store.add_gathered(e.day or self._today(), what.limit_key, int(n))
        return extra

    async def _after_wood(self, e: Errand, got: int, reason: str) -> list[Event]:
        """He chopped wood for a tool: he keeps it, makes the tool, and sets off on the errand that needed it."""
        r = e.then
        what = self._book.find(r.item)
        tell = " Tell them in one short sentence."
        if reason == "stopped" and e.timed_out:
            self._needs_tool = (r, self._clock())
            return [Event(r.player, "errand", f"Steve gave up chopping wood for {what.tool_name()}: it was taking too "
                                              f"long, so he can't gather the {r.count} {what.name} for "
                                              f"{self._call(r.player)}. They could give him one to keep.{tell}")]
        if reason == "stopped":  # called back or told to stay: the errand waits, like the rest of the queue
            self._store.enqueue(r)
            self._store.paused = True
            return [Event(r.player, "errand", f"Steve stopped chopping wood for {what.tool_name()}; the "
                                              f"{self._describe(r)} waits in his queue until someone says "
                                              f"'carry on'.{tell}")]
        made = await self._make_tool(what, back_to_table=True)
        if not made["ok"]:
            self._needs_tool = (r, self._clock())
            why = WHY.get(reason, "") if reason != "done" else made["message"]
            return [Event(r.player, "errand", f"Steve chopped {got} logs for {what.tool_name()} but couldn't make one "
                                              f"({why}), so he can't gather the {what.name} for "
                                              f"{self._call(r.player)}. They could give him one to keep.{tell}")]
        result = await self._start_within_limit(r, what, tool_made=True)
        return [Event(r.player, "errand", f"Steve chopped wood and {made['message']}. "
                                          f"{result['message'] if result['ok'] else 'But ' + result['message']}.{tell}")]

    @staticmethod
    def _trees(event: dict) -> str:
        """What happened to the trees: felled whole (our rule: no floating tops) and replanted."""
        trees, planted, unplanted = (int(event.get(k, 0)) for k in ("trees", "planted", "unplanted"))
        if not trees:
            return ""
        text = f" ({trees} whole tree{'s' if trees > 1 else ''}, every log so no tops are left floating"
        if planted:
            text += f", and planted {planted} sapling{'s' if planted > 1 else ''} where they stood"
        if unplanted:
            text += f"; he had no sapling to plant for {unplanted} of them"
        return text + ")"

    async def _store_in_chest(self, items: tuple[str, ...]) -> dict:
        chest = self._store.storage()
        if chest is None:
            return _fail("there's no storage chest")
        return await self._request_near("deposit", chest, timeout=45.0, items=list(items))

    async def _request_near(self, cmd: str, at: tuple[int, int, int], timeout: float, **params) -> dict:
        """Asks the body to do something at a block (the storage chest, a crafting table). Too far to
        walk, or no path: he hops over, like when he catches up with a player, and tries again."""
        x, y, z = at
        result = await self._body.request(cmd, timeout=timeout, x=x, y=y, z=z, **params)
        if not result["ok"] and result.get("reason") == "far":
            await self._game.teleport_bot_near(x, y, z)
            await asyncio.sleep(1.5)  # let the bot's client load the area
            result = await self._body.request(cmd, timeout=timeout, x=x, y=y, z=z, **params)
        return result

    async def _rejoin(self, player: str) -> str:
        """Back to the player after an errand with nothing to hand over. -> words for the summary."""
        if self._come_to is None or await self._game.check_player(player) is None:
            return ""
        await self._come_to(player)
        return f". He's on his way back to {self._call(player)}"

    async def _hand_over(self, player: str, items: tuple[str, ...]) -> str:
        if self._come_to is None or self._give_back is None or await self._game.check_player(player) is None:
            return f"{self._call(player)} isn't online, so he's keeping them for now"
        await self._come_to(player)
        for _ in range(WALK_BACK_S):
            if await self._near(player):
                break
            await asyncio.sleep(1)
        carrying = {s.item for s in await self._game.bot_items()}
        messages = [(await self._give_back(player, item=item))["message"] for item in items if item in carrying]
        return "; ".join(messages) or "he has none of it left to hand over"

    async def _near(self, player: str) -> bool:
        (_, mine), theirs = await self._game.bot_where(), await self._game.position(player)
        if mine is None or theirs is None:
            return False
        return sum((a - b) ** 2 for a, b in zip(mine, theirs)) ** 0.5 <= NEAR_ENOUGH
