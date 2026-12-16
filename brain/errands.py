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
TORCHES_FOR_A_CAVE = 4  # he won't go into caves for ore with fewer: he lights the way (left wall going in)
ERRAND_MAX_S = 600  # he comes back with what he has after 10 minutes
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

    def __post_init__(self):
        object.__setattr__(self, "deliver", self.deliver if self.deliver in ("chest", "build") else "me")


@dataclass(frozen=True)
class Queued:
    id: int
    request: Request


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
        rows = self._db.execute("SELECT id, player, item, count, deliver FROM queue ORDER BY id").fetchall()
        return [Queued(row[0], Request(*row[1:])) for row in rows]

    def enqueue(self, r: Request, first: bool = False) -> int:
        """Adds to the end (or the front: one that was next and has to wait a moment); returns its place
        in the queue (1 is next)."""
        if first:
            self._db.execute("INSERT INTO queue (id, player, item, count, deliver, added) "
                             "VALUES ((SELECT COALESCE(MIN(id), 1) - 1 FROM queue), ?, ?, ?, ?, ?)",
                             (r.player, r.item, r.count, r.deliver, time.time()))
            self._db.commit()
            return 1
        self._db.execute("INSERT INTO queue (player, item, count, deliver, added) VALUES (?, ?, ?, ?, ?)",
                         (r.player, r.item, r.count, r.deliver, time.time()))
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

    # ---- daily limits ----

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


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


class Errands:
    def __init__(self, book: GatherBook, store: ErrandStore, body: Body, game: Game,
                 call: Callable[[str], str] = lambda n: n, clock: Callable[[], float] = time.monotonic,
                 today: Callable[[], str] = lambda: time.strftime("%Y-%m-%d")):
        self._book, self._store, self._body, self._game, self._call, self._clock = book, store, body, game, call, clock
        self._today = today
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

    def left_today(self, what: Gatherable) -> int:
        """How many more of this Steve may gather today, after what he's already out for or promised."""
        key = what.limit_key
        waiting = [q.request for q in self._store.queue()]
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
        return f"He can gather {left} more {name} today, {what.daily_limit} a day being the limit"

    async def start(self, player: str, item: str, count: int, deliver: str) -> dict:
        """A player asks for an errand: it joins the end of the queue if he's busy, otherwise he sets off
        now. (Idle with a paused queue, a new request still goes now: the player asking is right there.)"""
        what = self._book.find(item)
        if what is None:
            if any(word in item.lower() for word in ("diamond", "emerald")):
                return _fail("diamonds and emeralds are treasure players find themselves: Steve never gathers those")
            return _fail(f"Steve can't gather {item!r} yet. He can gather: {', '.join(self._book.names())}")
        asked = int(count or 0) or 16
        count = max(1, min(asked, MAX_COUNT))
        stack = f"One stack ({MAX_COUNT}) per errand. " if asked > MAX_COUNT else ""
        left = self.left_today(what)
        if left <= 0:
            return _fail(f"Steve has gathered all the {what.name} he will today ({what.daily_limit} a day for everyone "
                         f"together, {what.rarity} as it is). He can do more tomorrow")
        trimmed = count > left
        count = min(count, left)
        if deliver == "chest" and self._store.storage() is None:
            return _fail("there's no storage chest yet: someone has to look at a chest and say 'Steve, this is the "
                         "storage chest' first (or he can bring it to them instead)")
        limit = stack + self._limit_note(what, count, left - count, trimmed)
        request = Request(player, what.item, count, deliver)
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
                                           f"himself after that, not now.{tool} {limit}"}
        result = await self._set_off(request, what)
        if result["ok"]:
            result["message"] += f". {limit}"
        return result

    async def _torches(self) -> int:
        return sum(s.count for s in await self._game.bot_items() if s.item == "torch")

    async def _has_tool(self, what: Gatherable) -> bool:
        return not what.tool or any(what.can_use(s.item) for s in await self._game.bot_items())

    async def _set_off(self, r: Request, what: Gatherable) -> dict:
        """Starts an errand, first making the tool it needs if he hasn't got one: at a crafting table
        near him, from what he carries, or from wood he chops for it first. Caves need torches too."""
        if what.how == "cave" and (torches := await self._torches()) < TORCHES_FOR_A_CAVE:
            self._needs_tool = (r, self._clock())  # torches given to him start it
            return _fail(f"to look for {what.name} in caves Steve needs some torches (at least {TORCHES_FOR_A_CAVE}; "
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
        self.current = Errand(r.player, what, r.count, r.deliver, self._clock(), day=self._today(), then=then)
        result = await self._body.request("gather", item=what.item, items=list(what.counts), blocks=list(what.blocks),
                                          count=r.count, how=what.how, protect=protect)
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
        result = await self.start(r.player, r.item, r.count, r.deliver)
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
        if e and not e.timed_out and self._clock() - e.started > ERRAND_MAX_S:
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
        return events

    async def _finish(self, e: Errand, event: dict) -> list[Event]:
        got, reason = int(event.get("got", 0)), str(event.get("reason", ""))
        if got:
            self._store.add_gathered(e.day or self._today(), e.what.limit_key, got)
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
            self._needs_tool, self._climb_need = (Request(e.player, e.what.item, e.count - got, e.deliver),
                                                  self._clock()), climb
            why = (f"the only trees left near him are too tall to reach from the ground. To fell one he needs {climb} "
                   f"blocks to build a pillar beside it (dirt, stone, gravel, logs of another wood or scaffolding), "
                   f"which he takes away again. Given that to keep "
                   f"(handed over or dropped at his feet), he goes back for the other {e.count - got} by himself")
        if reason in ("dark", "need_tool") and got < e.count:  # given what he lacks, he goes back for the rest
            self._needs_tool = (Request(e.player, e.what.item, e.count - got, e.deliver), self._clock())
            lacks = "some torches" if reason == "dark" else (e.what.tool_name() if e.what.tool else "a better tool")
            why += (f". Given {lacks} to keep (handed over or dropped at his feet), he goes back for the other "
                    f"{e.count - got} by himself")
        summary = (f"gathered all {got} {e.what.name}" if reason == "done"
                   else f"found none because {why}" if got == 0 and reason == "none_left"
                   else f"stopped after {got} of {e.count} {e.what.name} because {why}")
        if e.what.how == "tree":
            summary += self._trees(event)
        if e.deliver == "build" and self._for_build:
            return await self._for_build(e.player, summary, bool(e.bring_to or e.staying))
        if got == 0:
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary}, so he has "
                                              "nothing to hand over. Tell them in one short sentence.")]
        if e.staying:
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and is staying "
                                              f"put with the {e.what.name}; anyone can ask him for it. "
                                              "Tell them in one short sentence.")]
        if e.deliver == "build" and not e.bring_to:
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and keeps "
                                              "them to build with.")]
        to = e.bring_to or e.player
        if e.deliver == "chest" and not e.bring_to:
            stored = await self._store_in_chest(e.what.counts)
            if stored["ok"] and not stored.get("left"):
                return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and "
                                                  f"{stored['message']}. Tell them in one short sentence.")]
            summary += (f" and {stored['message']}" if stored["ok"]
                        else f" (he couldn't use the storage chest: {stored['message']})")
        handed = await self._hand_over(to, e.what.counts)
        return [Event(to, "errand", f"Steve's errand for {self._call(e.player)}: he {summary}. {handed}. "
                                    "Tell them in one short sentence.")]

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
