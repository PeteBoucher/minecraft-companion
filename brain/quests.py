"""Challenges: templates from knowledge/quests.yaml, progress checked over RCON,
scarce rewards, and Steve's gear upgrades. State lives in SQLite so challenges
survive restarts.

One active challenge per player. Collect challenges count what's in the inventory
right now (players keep their items); defeat and fish challenges count scoreboard
stats from when the challenge started.
"""

import logging
import random
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .game import BIOMES, ID_RE, SLOT_RE, STRUCTURES, Game, compass

log = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).parent / "knowledge" / "quests.yaml"
DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "quests.sqlite"
KINDS = {"collect", "defeat", "fish", "biome", "structure"}
SIZES = {"quick", "long"}
MAX_TRAVEL = 2000  # don't send anyone to a structure or biome further than this
ARRIVED = 40  # blocks from a structure's locate point that count as "there"
FISH_OBJECTIVE = "q_fish"
DISTANCE_BANDS = (1000, 500, 250, 100)  # Steve cheers each time a trip gets under one of these
RELOCATE_S = 30  # on a structure trip, look this often for a closer one of the same kind (any village will do)
CLOSER_BY = 32  # blocks: a structure has to be at least this much closer to switch to it


@dataclass(frozen=True)
class Event:
    player: str
    kind: str  # "done" or "progress" (the buddy adds "hint" and "returned")
    message: str  # a note for Steve's reply
    say: str = ""  # an exact line to post after it
    plain: bool = False  # say only the exact line, without the model's reply


def kill_objective(mob: str) -> str:
    return f"q_kill_{mob}"


@dataclass(frozen=True)
class Challenge:
    key: str
    size: str
    kind: str
    title: str
    goal: int = 1
    items: tuple[str, ...] = ()
    suffix: str = ""
    mob: str = ""
    target: str = ""
    targets: tuple[str, ...] = ()
    tip: str = ""
    look_blocks: tuple[str, ...] = ()  # what Steve scouts for while helping
    look_mobs: tuple[str, ...] = ()
    makes_from: tuple[str, ...] = ()  # ingredients: holding enough of these means no more scouting
    makes_each: int = 1  # ingredients per goal item (3 iron ingots per bucket)

    def counts(self, item_id: str) -> bool:
        return item_id in self.items or bool(self.suffix and item_id.endswith(self.suffix))

    def has_enough(self, inventory: dict[str, int]) -> bool:
        """The player already holds enough ingredients (plus finished items) to finish by crafting
        or smelting, so there's nothing left to find."""
        if self.kind != "collect" or not self.makes_from:
            return False
        done = sum(n for item, n in inventory.items() if self.counts(item))
        return done * self.makes_each + sum(inventory.get(i, 0) for i in self.makes_from) >= self.goal * self.makes_each


@dataclass(frozen=True)
class QuestBook:
    challenges: dict[str, Challenge]
    rewards: dict[str, list[tuple[str, int]]]
    daily_rewards: int
    steve_gear: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "QuestBook":
        data = yaml.safe_load(path.read_text())
        challenges = {key: challenge_from(key, c["size"], c) for key, c in data["challenges"].items()}
        rewards = {size: [(r["item"], int(r["count"])) for r in data["rewards"][size]] for size in SIZES}
        for item, count in (r for rs in rewards.values() for r in rs):
            if not ID_RE.match(item) or not 0 < count <= 64:
                raise ValueError(f"bad reward {item} x{count}")
        gear = [dict(tier) for tier in data.get("steve_gear") or []]
        for tier in gear:
            for slot, item in tier.items():
                if not SLOT_RE.match(slot) or not ID_RE.match(item):
                    raise ValueError(f"bad gear {slot}: {item}")
        return cls(challenges, rewards, int(data.get("daily_rewards", 3)), gear)


def challenge_from(key: str, size: str, c: dict) -> Challenge:
    """A validated Challenge from its YAML fields (see the top of quests.yaml)."""
    challenge = Challenge(
        key=key, size=size, kind=c["kind"], title=c["title"], goal=int(c.get("goal", 1)),
        items=tuple(c.get("items") or ()), suffix=c.get("suffix", ""), mob=c.get("mob", ""),
        target=c.get("target", ""), targets=tuple(c.get("targets") or ()), tip=c.get("tip", ""),
        look_blocks=tuple((c.get("look_for") or {}).get("blocks") or ()),
        look_mobs=tuple((c.get("look_for") or {}).get("mobs") or ()),
        makes_from=tuple((c.get("made_from") or {}).get("items") or ()),
        makes_each=int((c.get("made_from") or {}).get("each", 1)),
    )
    _validate(challenge)
    return challenge


def _validate(c: Challenge) -> None:
    problem = None
    if c.size not in SIZES or c.kind not in KINDS:
        problem = "size/kind"
    elif c.kind == "collect" and not (c.items or c.suffix):
        problem = "collect needs items or suffix"
    elif c.makes_each < 1 or not all(ID_RE.match(i) for i in (*c.items, *c.look_blocks, *c.look_mobs, *c.makes_from)) or (c.mob and not ID_RE.match(c.mob)):
        problem = "bad item or mob id"
    elif c.kind == "defeat" and not c.mob:
        problem = "defeat needs mob"
    elif c.kind == "structure" and c.target not in STRUCTURES:
        problem = "unknown structure"
    elif c.kind == "biome" and (not c.targets or any(t not in BIOMES for t in c.targets)):
        problem = "unknown biome"
    if problem:
        raise ValueError(f"challenge {c.key}: {problem}")


class QuestStore:
    def __init__(self, path: Path | str = DEFAULT_DB):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.row_factory = sqlite3.Row
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS quests (
                id INTEGER PRIMARY KEY,
                player TEXT NOT NULL,
                key TEXT NOT NULL,
                status TEXT NOT NULL,          -- active, done, abandoned
                baseline INTEGER NOT NULL DEFAULT 0,
                target TEXT, tx INTEGER, tz INTEGER,
                reward TEXT,
                started REAL NOT NULL,
                finished REAL
            )""")
        self._db.commit()

    def active(self, player: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM quests WHERE player = ? AND status = 'active'", (player,)).fetchone()

    def active_players(self) -> list[str]:
        return [r[0] for r in self._db.execute("SELECT player FROM quests WHERE status = 'active'")]

    def recent_keys(self, player: str, n: int = 3) -> list[str]:
        rows = self._db.execute("SELECT key FROM quests WHERE player = ? ORDER BY id DESC LIMIT ?", (player, n))
        return [r[0] for r in rows]

    def start(self, player: str, key: str, baseline: int = 0, target: str | None = None,
              tx: int | None = None, tz: int | None = None, now: float | None = None) -> int:
        cur = self._db.execute(
            "INSERT INTO quests (player, key, status, baseline, target, tx, tz, started) VALUES (?, ?, 'active', ?, ?, ?, ?, ?)",
            (player, key, baseline, target, tx, tz, now or time.time()))
        self._db.commit()
        return cur.lastrowid

    def retarget(self, quest_id: int, tx: int, tz: int) -> None:
        self._db.execute("UPDATE quests SET tx = ?, tz = ? WHERE id = ?", (tx, tz, quest_id))
        self._db.commit()

    def finish(self, quest_id: int, status: str, reward: str | None = None, now: float | None = None) -> None:
        self._db.execute("UPDATE quests SET status = ?, reward = ?, finished = ? WHERE id = ?",
                         (status, reward, now or time.time(), quest_id))
        self._db.commit()

    def rewarded_today(self, player: str, now: float | None = None) -> int:
        t = time.localtime(now or time.time())
        midnight = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        return self._db.execute(
            "SELECT COUNT(*) FROM quests WHERE player = ? AND status = 'done' AND reward IS NOT NULL AND finished >= ?",
            (player, midnight)).fetchone()[0]

    def completed_total(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM quests WHERE status = 'done'").fetchone()[0]


async def closer_structure(game: Game, last: dict, key, player: str, target: str,
                           pos: tuple[float, float, float], tx: int, tz: int,
                           clock: Callable[[], float] = time.monotonic) -> tuple[int, int] | None:
    """A trip to "the nearest village" is done at any village: if one is now clearly closer to the
    player than the one picked at the start, the trip goes there instead. Throttled per trip,
    since `locate` runs on the server thread."""
    now = clock()
    if now - last.get(key, float("-inf")) < RELOCATE_S:
        return None
    last[key] = now
    found = await game.locate_structure(player, target)
    if found is None:
        return None
    current = ((tx - pos[0]) ** 2 + (tz - pos[2]) ** 2) ** 0.5
    return (found.x, found.z) if found.distance + CLOSER_BY < current else None


def _ok(message: str, say: str = "") -> dict:
    """say: an exact line the brain posts in chat after Steve's reply. The 8B model
    garbles details (drops counts, invents rewards), so players get them verbatim."""
    return {"ok": True, "message": message, **({"say": say} if say else {})}


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


def _name(item_id: str) -> str:
    return item_id.replace("_", " ")


def _place(target: str) -> str:
    """Structure or biome key as a singular place name ("trial_chambers" -> "trial chamber")."""
    return {"trial_chambers": "trial chamber", "mushroom_fields": "mushroom fields biome"}.get(target, _name(target))


@dataclass
class Progress:
    done: int
    goal: int
    extra: str = ""  # e.g. direction to the target
    distance: int | None = None  # blocks to go, for biome and structure challenges

    @property
    def complete(self) -> bool:
        return self.done >= self.goal


class QuestMaster:
    def __init__(self, book: QuestBook, store: QuestStore, game: Game,
                 call: Callable[[str], str] = lambda n: n, rng: random.Random | None = None):
        self._book, self._store, self._game, self._call = book, store, game, call
        self._rng = rng or random.Random()
        self._seen: dict[int, int] = {}  # quest id -> last progress (count, or distance band) seen by poll
        self._relocated: dict[int, float] = {}  # quest id -> when we last looked for a closer structure

    def steve_mainhand(self) -> str | None:
        """The weapon Steve has earned (he keeps it when giving items back)."""
        tier = min(self._store.completed_total(), len(self._book.steve_gear))
        return self._book.steve_gear[tier - 1].get("weapon.mainhand") if tier else None

    def challenge_of(self, player: str) -> Challenge | None:
        row = self._store.active(player)
        return self._book.challenges.get(row["key"]) if row else None

    async def setup(self) -> None:
        """Scoreboard objectives for defeat and fish challenges, and Steve's earned gear."""
        mobs = sorted({c.mob for c in self._book.challenges.values() if c.kind == "defeat"})
        for mob in mobs:
            await self._game.ensure_objective(kill_objective(mob), f"minecraft.killed:minecraft.{mob}")
        await self._game.ensure_objective(FISH_OBJECTIVE, "minecraft.custom:minecraft.fish_caught")
        await self.dress_steve()

    async def dress_steve(self) -> str:
        """Put on the gear for the challenges completed so far. Returns what he wears."""
        tier = min(self._store.completed_total(), len(self._book.steve_gear))
        if tier == 0:
            return ""
        gear = self._book.steve_gear[tier - 1]
        for slot, item in gear.items():
            if slot != "weapon.mainhand":
                await self._game.equip_bot(slot, item)
                continue
            # The weapon goes into his inventory, not over whatever is in his hand; his body
            # holds the best weapon he has. Earlier, weaker earned weapons are taken away.
            for old in {t.get(slot) for t in self._book.steve_gear[:tier - 1]} - {item, None}:
                await self._game.clear_bot(old)
            await self._game.give_bot_once(item)
        return ", ".join(_name(i) for i in gear.values())

    # ---- tools ----

    async def start(self, player: str, size: str) -> dict:
        size = size if size in SIZES else "quick"
        who = self._call(player)
        if (row := self._store.active(player)) is not None:
            challenge = self._book.challenges[row["key"]]
            progress = await self._progress(player, row, challenge)
            return _fail(f"{who} already has a challenge: {challenge.title} ({self._describe(progress)}). "
                         f"They can finish it or give it up first")
        recent = set(self._store.recent_keys(player))
        options = [c for c in self._book.challenges.values() if c.size == size and c.key not in recent]
        self._rng.shuffle(options)
        inventory = await self._game.inventory(player)
        for challenge in options:
            started = await self._try_start(player, challenge, inventory)
            if started:
                break
        else:
            return _fail(f"couldn't find a good {size} challenge for {who} right here")
        rewards_left = self._book.daily_rewards - self._store.rewarded_today(player)
        prize = (f"a {'small' if size == 'quick' else 'big'} surprise reward from Steve's chest" if rewards_left > 0
                 else "no reward today (the daily rewards are used up), but it still counts")
        message = f"new {size} challenge for {who}: {challenge.title}. Tip: {challenge.tip}"
        say = f"New quest for {who}: {challenge.title}! Tip: {challenge.tip}"
        if started.extra:
            message += f" {started.extra}."
            say += f" {started.extra}."
        return _ok(f"{message} When it's done: {prize}", say)

    async def check(self, player: str) -> dict:
        """Progress on the player's challenge; completes it (and rewards) if it's done."""
        row = self._store.active(player)
        who = self._call(player)
        if row is None:
            return _fail(f"{who} has no challenge right now; they can ask Steve for one")
        challenge = self._book.challenges.get(row["key"])
        if challenge is None:
            self._store.finish(row["id"], "abandoned")
            return _fail(f"{who}'s old challenge doesn't exist anymore; they can ask for a new one")
        progress = await self._progress(player, row, challenge)
        if progress.complete:
            return _ok(*await self._complete(player, row, challenge))
        status = self._describe(progress)
        return _ok(f"{who}'s challenge: {challenge.title}. {status}. Tip: {challenge.tip}",
                   f"{who}'s quest: {challenge.title}. {status[0].upper()}{status[1:]}.")

    async def give_up(self, player: str) -> dict:
        row = self._store.active(player)
        if row is None:
            return _fail(f"{self._call(player)} has no challenge to give up")
        self._store.finish(row["id"], "abandoned")
        title = self._book.challenges[row["key"]].title if row["key"] in self._book.challenges else row["key"]
        return _ok(f"{self._call(player)} gave up the challenge '{title}'; they can ask for a new one any time")

    async def poll(self, online: set[str]) -> list["Event"]:
        """Check every online player's challenge. Returns completions, plus progress worth
        cheering: the count went up, or they got through another distance band on a trip."""
        events = []
        for player in self._store.active_players():
            if player not in online:
                continue
            row = self._store.active(player)
            challenge = self._book.challenges.get(row["key"]) if row else None
            if challenge is None:
                continue
            try:
                progress = await self._progress(player, row, challenge)
                if progress.complete:
                    message, say = await self._complete(player, row, challenge)
                    events.append(Event(player, "done", message, say))
                elif (cheer := self._cheer(player, row["id"], challenge, progress)) is not None:
                    events.append(Event(player, "progress", cheer))
            except Exception:
                log.exception("checking %s's challenge failed", player)
        return events

    def _cheer(self, player: str, quest_id: int, c: Challenge, p: Progress) -> str | None:
        who = self._call(player)
        if p.distance is not None:
            level = sum(p.distance < band for band in DISTANCE_BANDS)  # 0 far away .. 4 under 100 blocks
            before = self._seen.setdefault(quest_id, level)
            self._seen[quest_id] = max(before, level)
            return f"{who} is getting closer on '{c.title}': {p.extra}" if level > before else None
        before = self._seen.setdefault(quest_id, p.done)
        self._seen[quest_id] = max(before, p.done)
        return (f"{who}'s progress on '{c.title}': {p.done} of {p.goal} done, {p.goal - p.done} to go"
                if p.done > before else None)

    # ---- internals ----

    async def _try_start(self, player: str, c: Challenge, inventory: dict[str, int]) -> Progress | None:
        if c.kind == "collect":
            if sum(n for k, n in inventory.items() if c.counts(k)) >= c.goal:
                return None  # they already have it: no free win
            self._store.start(player, c.key)
            return Progress(0, c.goal)
        if c.kind in ("defeat", "fish"):
            objective = kill_objective(c.mob) if c.kind == "defeat" else FISH_OBJECTIVE
            self._store.start(player, c.key, baseline=await self._game.score(player, objective))
            return Progress(0, c.goal)
        if await self._game.dimension(player) != "overworld":
            return None
        pos = await self._game.position(player)
        if pos is None:
            return None
        if c.kind == "structure":
            candidates = [c.target]
            locate = self._game.locate_structure
        else:
            candidates = list(c.targets)
            self._rng.shuffle(candidates)
            locate = self._game.locate_biome
        for target in candidates:
            if c.kind == "biome" and await self._game.in_biome(player, target):
                continue  # already standing in it
            found = await locate(player, target)
            if found and found.distance <= MAX_TRAVEL:
                self._store.start(player, c.key, target=target, tx=found.x, tz=found.z)
                place = _place(target)
                where = f"{found.distance} blocks {compass(found.x - pos[0], found.z - pos[2])} of {self._call(player)}"
                return Progress(0, 1, f"The nearest {place} is about {where}")
        return None

    async def _progress(self, player: str, row: sqlite3.Row, c: Challenge) -> Progress:
        if c.kind == "collect":
            inventory = await self._game.inventory(player)
            worn = await self._game.equipment(player)  # a shield in the offhand counts too
            have = sum(n for k, n in inventory.items() if c.counts(k)) + sum(1 for k in worn.values() if c.counts(k))
            return Progress(min(have, c.goal), c.goal)
        if c.kind in ("defeat", "fish"):
            objective = kill_objective(c.mob) if c.kind == "defeat" else FISH_OBJECTIVE
            return Progress(max(0, min(await self._game.score(player, objective) - row["baseline"], c.goal)), c.goal)
        if await self._game.dimension(player) != "overworld":
            return Progress(0, 1, "They need to be in the Overworld for this one")
        pos = await self._game.position(player)
        if pos is None:
            return Progress(0, 1)
        tx, tz = row["tx"], row["tz"]
        if c.kind == "structure" and (closer := await closer_structure(
                self._game, self._relocated, row["id"], player, str(row["target"]), pos, tx, tz)):
            tx, tz = closer
            self._store.retarget(row["id"], tx, tz)
        dx, dz = tx - pos[0], tz - pos[2]
        distance = round((dx * dx + dz * dz) ** 0.5)
        place = _place(str(row["target"]))
        if c.kind == "biome":
            arrived = await self._game.in_biome(player, row["target"])
        else:
            arrived = distance <= ARRIVED
        return Progress(1 if arrived else 0, 1, "" if arrived else f"The {place} is about {distance} blocks {compass(dx, dz)}",
                        None if arrived else distance)

    def _describe(self, p: Progress) -> str:
        if p.goal == 1 and p.extra:
            return p.extra
        text = f"progress {p.done} of {p.goal}"
        return f"{text}. {p.extra}" if p.extra else text

    async def _complete(self, player: str, row: sqlite3.Row, c: Challenge) -> tuple[str, str]:
        """Finish the challenge: reward, record, maybe new gear. Returns (note, exact chat line)."""
        who = self._call(player)
        reward = None
        if self._store.rewarded_today(player) < self._book.daily_rewards:
            item, count = self._rng.choice(self._book.rewards[c.size])
            if await self._game.give(player, item, count):
                reward = f"{count} {_name(item)}"
        self._store.finish(row["id"], "done", reward)
        message = f"{who} completed the challenge '{c.title}'!"
        say = f"Quest complete, {who}: {c.title}!"
        if reward:
            message += f" Steve gave them a reward: {reward}."
            say += f" Reward: {reward}."
        else:
            message += f" No reward this time: the daily limit of {self._book.daily_rewards} rewards is used up, come back tomorrow."
            say += " No reward left today, come back tomorrow!"
        if self._store.completed_total() <= len(self._book.steve_gear):
            gear = await self.dress_steve()
            message += f" Steve earned new gear for himself too and is now wearing: {gear}."
        return message, say
