"""Errands: a player sends Steve off on his own to gather something ("Steve, get me 20 sand"),
and he brings it back or puts it in the storage chest.

The body does the walking and digging. Here we check what he may gather (knowledge/gather.yaml),
whether he has the tool for it, remember the storage chest, and finish the job when the body
says it's over: hand the items to the player, or store them."""

import asyncio
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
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
ERRAND_MAX_S = 600  # he comes back with what he has after 10 minutes
WAIT_FOR_TOOL_S = 300  # an errand he couldn't start for want of a tool starts by itself if he's given one this soon
STORAGE_ZONE = 8  # blocks around the storage chest Steve never digs
NEAR_ENOUGH = 6  # blocks: close enough to hand things over
WALK_BACK_S = 30  # how long to wait for him to walk over before handing things over anyway
# Mining level of each tool material: a stone pickaxe mines what a wooden one does, and iron.
TIER = {"wooden": 0, "golden": 0, "stone": 1, "copper": 1, "iron": 2, "diamond": 3, "netherite": 4}
WHY = {
    "none_left": "he couldn't find any more nearby",
    "need_tool": "he hasn't got the right tool",
    "hurt": "he got hurt and came away to heal",
    "full": "his pockets are full (a player can ask for their stuff back to make room)",
    "died": "he was knocked out (he keeps his things)",
    "error": "something went wrong",
}


@dataclass(frozen=True)
class Gatherable:
    item: str
    blocks: tuple[str, ...]
    tool: str | None  # pickaxe, shovel, axe
    tier: str
    rarity: str
    how: str = "surface"  # surface: the top layer only; face: the sides of cliffs and hills; tree: whole trees
    items: tuple[str, ...] = ()  # what counts towards the errand (any kind of log); default just the item

    @property
    def counts(self) -> tuple[str, ...]:
        return self.items or (self.item,)

    @property
    def name(self) -> str:
        return self.item.replace("_", " ")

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
            how = entry.get("how", "surface")
            assert how in ("surface", "face", "tree"), f"{key}: unknown way to dig {how}"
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


class ErrandStore:
    """The storage chest, kept between restarts."""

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
        self._db.commit()

    def storage(self) -> tuple[int, int, int] | None:
        row = self._db.execute("SELECT x, y, z FROM storage WHERE id = 1").fetchone()
        return tuple(row) if row else None

    def set_storage(self, x: int, y: int, z: int, player: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO storage (id, x, y, z, set_by, set_at) VALUES (1, ?, ?, ?, ?, ?)",
                         (x, y, z, player, time.time()))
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


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


class Errands:
    def __init__(self, book: GatherBook, store: ErrandStore, body: Body, game: Game,
                 call: Callable[[str], str] = lambda n: n, clock: Callable[[], float] = time.monotonic):
        self._book, self._store, self._body, self._game, self._call, self._clock = book, store, body, game, call, clock
        self.current: Errand | None = None
        self._needs_tool: tuple[str, str, int, str, float] | None = None  # (player, item, count, deliver, when)
        self._come_to: Callable[[str], Awaitable[dict]] | None = None
        self._give_back: Callable[..., Awaitable[dict]] | None = None

    def connect(self, come_to: Callable[[str], Awaitable[dict]], give_back: Callable[..., Awaitable[dict]]) -> None:
        """Steve's own moves and hand-overs live in the Toolbox, which also starts errands."""
        self._come_to, self._give_back = come_to, give_back

    @property
    def busy(self) -> bool:
        return self.current is not None

    async def start(self, player: str, item: str, count: int, deliver: str) -> dict:
        what = self._book.find(item)
        if what is None:
            if any(word in item.lower() for word in ("diamond", "emerald")):
                return _fail("diamonds and emeralds are treasure players find themselves: Steve never gathers those")
            return _fail(f"Steve can't gather {item!r} yet. He can gather: {', '.join(self._book.names())}")
        if self.current:
            return _fail(f"Steve is already out gathering {self.current.what.name} for {self._call(self.current.player)}")
        count = max(1, min(int(count or 0) or 16, MAX_COUNT))
        if deliver == "chest" and self._store.storage() is None:
            return _fail("there's no storage chest yet: someone has to look at a chest and say 'Steve, this is the "
                         "storage chest' first (or he can bring it to them instead)")
        if what.tool and not any(what.can_use(s.item) for s in await self._game.bot_items()):
            self._needs_tool = (player, item, count, deliver, self._clock())
            return _fail(f"to gather {what.name} Steve needs {what.tool_name()}, and he hasn't got one. Ask "
                         f"{self._call(player)} to throw him one (and say it's for him to keep)")
        protect = []
        if (chest := self._store.storage()) is not None:
            protect.append({"x": chest[0], "y": chest[1], "z": chest[2], "r": STORAGE_ZONE})
        # Set before asking the body: it can finish (nothing to dig, no room) before it even answers.
        self.current = Errand(player, what, count, "chest" if deliver == "chest" else "me", self._clock())
        result = await self._body.request("gather", item=what.item, items=list(what.counts), blocks=list(what.blocks),
                                          count=count, how=what.how, protect=protect)
        if not result["ok"]:
            if self.current and self.current.what is what:
                self.current = None
            return _fail(f"Steve couldn't set off: {result['message']}")
        where = "put them in the storage chest" if deliver == "chest" else f"bring them back to {self._call(player)}"
        log.info("errand for %s: %d %s -> %s", player, count, what.item, deliver)
        return {"ok": True, "message": f"Steve is heading off on his own to gather {count} {what.name}, then he'll "
                                       f"{where}. He's left {self._call(player)}'s side for now"}

    async def got_tool(self) -> dict | None:
        """Steve was just given something. If an errand was waiting for a tool and now he has one,
        he sets off on it. Returns that start's result, or None if nothing was waiting."""
        waiting, self._needs_tool = self._needs_tool, None
        if waiting is None or self.current or self._clock() - waiting[4] > WAIT_FOR_TOOL_S:
            return None
        player, item, count, deliver, _ = waiting
        if await self._game.check_player(player) is None:
            return None
        result = await self.start(player, item, count, deliver)
        if not result["ok"]:
            self._needs_tool = None  # still not the right tool: don't keep retrying on every gift
            return None
        return result

    async def recall(self, player: str) -> None:
        """Called back ('Steve, come here'): the body drops the errand when it gets the move, and
        Steve hands over whatever he gathered so far to this player."""
        if self.current:
            self.current.bring_to = player

    def halt(self) -> None:
        """Told to stop or stay: the body drops the errand and Steve stays where he is."""
        if self.current:
            self.current.staying = True

    def status(self) -> dict:
        e = self.current
        if e is None:
            return {"ok": True, "message": "Steve isn't on an errand"}
        minutes = round((self._clock() - e.started) / 60)
        return {"ok": True, "message": f"Steve is gathering {e.count} {e.what.name} for {self._call(e.player)} "
                                       f"({minutes} min so far)"}

    async def set_storage(self, player: str) -> dict:
        result = await self._body.request("look_target", username=player)
        if not result["ok"]:
            return _fail(f"{result['message']}: stand next to the chest and look at it")
        b = result["block"]
        self._store.set_storage(int(b["x"]), int(b["y"]), int(b["z"]), player)
        log.info("storage chest set by %s at %s %s %s", player, b["x"], b["y"], b["z"])
        return {"ok": True, "message": f"that {b['name'].replace('_', ' ')} is now the storage chest: errands can "
                                       "end there, and Steve never digs near it"}

    async def tick(self) -> None:
        """Too long out: he stops and comes back with what he has."""
        e = self.current
        if e and not e.timed_out and self._clock() - e.started > ERRAND_MAX_S:
            e.timed_out = True
            log.info("errand took too long; stopping")
            await self._body.request("stop_work")

    async def on_body(self, event: dict) -> list[Event]:
        """The body's errand events. Progress is only logged; the end of an errand is delivered."""
        e = self.current
        if event.get("type") != "errand_done" or e is None:
            return []
        self.current = None
        got, reason = int(event.get("got", 0)), str(event.get("reason", ""))
        if reason == "stopped" and e.timed_out:
            why = "it was taking too long"
        elif reason == "stopped":
            why = "he was told to stop" if e.staying else "he was called back"
        else:
            why = WHY.get(reason, "")
        if reason == "need_tool":
            why = f"{event.get('block', 'that').replace('_', ' ')} needs {e.what.tool_name() if e.what.tool else 'a better tool'}"
        summary = (f"gathered all {got} {e.what.name}" if reason == "done"
                   else f"stopped after {got} of {e.count} {e.what.name} because {why}")
        if e.what.how == "tree":
            summary += self._trees(event)
        if got == 0:
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary}, so he has "
                                              "nothing to hand over. Tell them in one short sentence.")]
        if e.staying:
            return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and is staying "
                                              f"put with the {e.what.name}; anyone can ask him for it. "
                                              "Tell them in one short sentence.")]
        to = e.bring_to or e.player
        if e.deliver == "chest" and not e.bring_to:
            stored = await self._store_in_chest(e.what.counts)
            if stored["ok"]:
                return [Event(e.player, "errand", f"Steve's errand for {self._call(e.player)}: he {summary} and "
                                                  f"{stored['message']}. Tell them in one short sentence.")]
            summary += f" (he couldn't use the storage chest: {stored['message']})"
        handed = await self._hand_over(to, e.what.counts)
        return [Event(to, "errand", f"Steve's errand for {self._call(e.player)}: he {summary}. {handed}. "
                                    "Tell them in one short sentence.")]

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
        x, y, z = chest
        result = await self._body.request("deposit", timeout=45.0, x=x, y=y, z=z, items=list(items))
        if not result["ok"] and result.get("far"):
            await self._game.teleport_bot_near(x, y, z)  # too far to walk, or no path: hop over like when he catches up
            await asyncio.sleep(1.5)  # let the bot's client load the area
            result = await self._body.request("deposit", timeout=45.0, x=x, y=y, z=z, items=list(items))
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
