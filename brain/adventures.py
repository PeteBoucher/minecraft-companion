"""Adventures: short story chains of challenge steps, shared by a party of players.

Definitions come from knowledge/adventures.yaml (and, later, from the model's remixes); each
started adventure stores its full definition as JSON, so it plays out the same after a restart
or an edit of the file. Progress is the party's:
  defeat, fish       counts add up across members since the step began (scoreboard, works offline)
  collect            the best online member's inventory (one person holding the items is enough)
  structure, biome   one online member getting there

The story and step details are posted word for word ("say"); Steve's model only reacts to them.
"""

import json
import logging
import math
import random
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import yaml

from .game import ID_RE, Game, compass
from .quests import (ARRIVED, DEFAULT_DB, DISTANCE_BANDS, FISH_OBJECTIVE, MAX_TRAVEL, Challenge, Event, Progress,
                     _place, _validate, challenge_from, kill_objective)
from .trips import Trips

log = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).parent / "knowledge" / "adventures.yaml"
STORY_MAX = 160
SAY_MAX = 250  # the brain cuts exact lines at this length
REMIX_CHANCE = 0.5  # how often a new adventure is one the model made up (when one is ready)
REMIX_EXTRA = {"village", "iron"}  # long challenges that still fit a short made-up adventure, besides the quick ones
# The model's text is posted word for word to a 10-year-old: anything with these is thrown away.
UNSUITABLE = re.compile(r"\b(kill\w*|blood\w*|dead|death|die|dies|dying|murder\w*|gun\w*|hate\w*|stupid|idiot|"
                        r"scar(y|ier|iest)|terrif\w*|horror|creepy|weapon\w*|war|evil|demon\w*|hell)\b", re.IGNORECASE)
TYPOGRAPHY = str.maketrans({"\u2014": " - ", "\u2013": " - ", "\u2018": "'", "\u2019": "'", "\u201c": '"',
                            "\u201d": '"', "\u2026": "..."})


@dataclass(frozen=True)
class Step:
    challenge: Challenge
    story: str


@dataclass(frozen=True)
class Adventure:
    key: str
    title: str
    intro: str
    outro: str
    steps: tuple[Step, ...]

    def to_json(self) -> str:
        return json.dumps({"key": self.key, "title": self.title, "intro": self.intro, "outro": self.outro,
                           "steps": [{"story": s.story, "challenge": asdict(s.challenge)} for s in self.steps]})

    @classmethod
    def from_json(cls, text: str) -> "Adventure":
        d = json.loads(text)
        steps = []
        for s in d["steps"]:
            c = {k: tuple(v) if isinstance(v, list) else v for k, v in s["challenge"].items()}
            steps.append(Step(Challenge(**c), s["story"]))
        return cls(d["key"], d["title"], d["intro"], d["outro"], tuple(steps))


def validate_adventure(adventure: Adventure) -> None:
    """Raises ValueError if anything is off. Also used on the model's remixes."""
    if not ID_RE.match(adventure.key) or not 2 <= len(adventure.steps) <= 5:
        raise ValueError(f"adventure {adventure.key}: bad key or step count")
    for text in (adventure.title, adventure.intro, adventure.outro, *(s.story for s in adventure.steps)):
        if not text or len(text) > STORY_MAX:
            raise ValueError(f"adventure {adventure.key}: text missing or over {STORY_MAX} characters: {text!r}")
    for step in adventure.steps:
        _validate(step.challenge)


def _step(raw: dict, challenges: dict[str, Challenge], where: str) -> Step:
    if "challenge" in raw:
        base = challenges.get(raw["challenge"])
        if base is None:
            raise ValueError(f"{where}: unknown challenge {raw['challenge']!r}")
        c = replace(base, size="long", title=raw.get("title", base.title), goal=int(raw.get("goal", base.goal)),
                    tip=raw.get("tip", base.tip))
    else:
        c = challenge_from(where, "long", raw)
    return Step(c, str(raw.get("story", "")))


@dataclass(frozen=True)
class AdventureBook:
    adventures: dict[str, Adventure]
    rewards: list[tuple[str, int]]
    challenges: dict[str, Challenge] = field(default_factory=dict)  # what remixed steps can be built from

    @classmethod
    def load(cls, challenges: dict[str, Challenge], path: Path = DEFAULT_PATH) -> "AdventureBook":
        data = yaml.safe_load(path.read_text())
        adventures = {}
        for key, a in data["adventures"].items():
            steps = tuple(_step(s, challenges, f"{key}_{i + 1}") for i, s in enumerate(a["steps"]))
            adventure = Adventure(key, a["title"], a["intro"], a["outro"], steps)
            validate_adventure(adventure)
            adventures[key] = adventure
        rewards = [(r["item"], int(r["count"])) for r in data["rewards"]]
        for item, count in rewards:
            if not ID_RE.match(item) or not 0 < count <= 64:
                raise ValueError(f"bad reward {item} x{count}")
        return cls(adventures, rewards, dict(challenges))


def clean_text(text: str) -> str:
    """Model text made fit for chat: plain characters only (no emoji), one line, and cut back to
    whole sentences if it runs long."""
    text = str(text).translate(TYPOGRAPHY)
    text = re.sub(r"[^\x20-\x7e]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > STORY_MAX:
        cut = max(text.rfind(end, 0, STORY_MAX) for end in ".!?")
        text = text[:cut + 1] if cut > 20 else text
    return text


def remix_from(raw: dict, challenges: dict[str, Challenge], key: str) -> Adventure:
    """An Adventure from the model's make_adventure arguments. Raises ValueError if it's not usable."""
    try:
        steps_raw = list(raw["steps"])
        keys = [str(s["challenge"]) for s in steps_raw]
        steps = tuple(_step({"challenge": k, "story": clean_text(s["story"])}, challenges, f"{key}_{i + 1}")
                      for i, (k, s) in enumerate(zip(keys, steps_raw)))
        adventure = Adventure(key, clean_text(raw["title"]), clean_text(raw["intro"]), clean_text(raw["outro"]), steps)
    except (KeyError, TypeError) as e:
        raise ValueError(f"remix is missing something: {e}") from e
    if len(set(keys)) != len(keys):
        raise ValueError("remix repeats a challenge")
    if sum(s.challenge.kind in ("structure", "biome") for s in steps) > 1:
        raise ValueError("remix has more than one trip")
    validate_adventure(adventure)
    texts = (adventure.title, adventure.intro, adventure.outro, *(s.story for s in adventure.steps))
    if any(UNSUITABLE.search(text) for text in texts):
        raise ValueError("remix has unsuitable words")
    return adventure


def remix_choices(challenges: dict[str, Challenge]) -> dict[str, str]:
    """Challenges the model may build an adventure from: the quick ones, plus a couple of easy long ones."""
    return {k: f"{c.title} ({c.tip})" for k, c in challenges.items() if c.size == "quick" or k in REMIX_EXTRA}


class AdventureStore:
    def __init__(self, path: Path | str = DEFAULT_DB):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.row_factory = sqlite3.Row
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS adventures (
                id INTEGER PRIMARY KEY,
                key TEXT NOT NULL,
                definition TEXT NOT NULL,       -- the Adventure as JSON, as it was when started
                leader TEXT NOT NULL,
                status TEXT NOT NULL,           -- active, done, abandoned
                step INTEGER NOT NULL DEFAULT 0,
                target TEXT, tx INTEGER, tz INTEGER,
                started REAL NOT NULL,
                finished REAL
            );
            CREATE TABLE IF NOT EXISTS party (
                adventure INTEGER NOT NULL,
                player TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                baseline INTEGER NOT NULL DEFAULT 0,  -- score when the current step began
                reward TEXT,                          -- owed or given at the end
                rewarded REAL,                        -- when it was handed over
                PRIMARY KEY (adventure, player)
            );""")
        self._db.commit()

    def active_for(self, player: str) -> sqlite3.Row | None:
        return self._db.execute(
            "SELECT a.* FROM adventures a JOIN party p ON p.adventure = a.id "
            "WHERE p.player = ? AND p.active = 1 AND a.status = 'active'", (player,)).fetchone()

    def get(self, adventure_id: int) -> sqlite3.Row:
        return self._db.execute("SELECT * FROM adventures WHERE id = ?", (adventure_id,)).fetchone()

    def active_ids(self) -> list[int]:
        return [r[0] for r in self._db.execute("SELECT id FROM adventures WHERE status = 'active'")]

    def members(self, adventure_id: int) -> list[sqlite3.Row]:
        return self._db.execute("SELECT * FROM party WHERE adventure = ? AND active = 1 ORDER BY rowid",
                                (adventure_id,)).fetchall()

    def recent_keys(self, player: str, n: int = 2) -> list[str]:
        rows = self._db.execute("SELECT a.key FROM adventures a JOIN party p ON p.adventure = a.id "
                                "WHERE p.player = ? ORDER BY a.id DESC LIMIT ?", (player, n))
        return [r[0] for r in rows]

    def create(self, adventure: Adventure, leader: str, now: float | None = None) -> int:
        cur = self._db.execute("INSERT INTO adventures (key, definition, leader, status, started) VALUES (?, ?, ?, 'active', ?)",
                               (adventure.key, adventure.to_json(), leader, now or time.time()))
        self._db.execute("INSERT INTO party (adventure, player) VALUES (?, ?)", (cur.lastrowid, leader))
        self._db.commit()
        return cur.lastrowid

    def join(self, adventure_id: int, player: str, baseline: int = 0) -> None:
        self._db.execute("INSERT INTO party (adventure, player, baseline) VALUES (?, ?, ?) "
                         "ON CONFLICT (adventure, player) DO UPDATE SET active = 1, baseline = excluded.baseline",
                         (adventure_id, player, baseline))
        self._db.commit()

    def leave(self, adventure_id: int, player: str) -> None:
        self._db.execute("UPDATE party SET active = 0 WHERE adventure = ? AND player = ?", (adventure_id, player))
        self._db.commit()

    def set_leader(self, adventure_id: int, player: str) -> None:
        self._db.execute("UPDATE adventures SET leader = ? WHERE id = ?", (player, adventure_id))
        self._db.commit()

    def set_step(self, adventure_id: int, step: int, target: str | None = None, tx: int | None = None,
                 tz: int | None = None) -> None:
        self._db.execute("UPDATE adventures SET step = ?, target = ?, tx = ?, tz = ? WHERE id = ?",
                         (step, target, tx, tz, adventure_id))
        self._db.commit()

    def retarget(self, adventure_id: int, step: int, tx: int, tz: int) -> bool:
        """Send a trip somewhere else, unless the party has moved on from that step in the meantime."""
        cur = self._db.execute("UPDATE adventures SET tx = ?, tz = ? WHERE id = ? AND step = ? AND status = 'active'",
                               (tx, tz, adventure_id, step))
        self._db.commit()
        return cur.rowcount > 0

    def set_baseline(self, adventure_id: int, player: str, baseline: int) -> None:
        self._db.execute("UPDATE party SET baseline = ? WHERE adventure = ? AND player = ?",
                         (baseline, adventure_id, player))
        self._db.commit()

    def finish(self, adventure_id: int, status: str, now: float | None = None) -> None:
        self._db.execute("UPDATE adventures SET status = ?, finished = ? WHERE id = ?",
                         (status, now or time.time(), adventure_id))
        self._db.commit()

    def owe(self, adventure_id: int, player: str, reward: str) -> None:
        self._db.execute("UPDATE party SET reward = ? WHERE adventure = ? AND player = ?", (reward, adventure_id, player))
        self._db.commit()

    def owed(self, player: str) -> list[sqlite3.Row]:
        return self._db.execute("SELECT * FROM party WHERE player = ? AND reward IS NOT NULL AND rewarded IS NULL",
                                (player,)).fetchall()

    def mark_rewarded(self, adventure_id: int, player: str, now: float | None = None) -> None:
        self._db.execute("UPDATE party SET rewarded = ? WHERE adventure = ? AND player = ?",
                         (now or time.time(), adventure_id, player))
        self._db.commit()

    def rewarded_today(self, player: str, now: float | None = None) -> int:
        """Adventures finished today that earned this player a reward (handed over or still owed)."""
        t = time.localtime(now or time.time())
        midnight = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        return self._db.execute(
            "SELECT COUNT(*) FROM party p JOIN adventures a ON a.id = p.adventure "
            "WHERE p.player = ? AND p.reward IS NOT NULL AND a.finished >= ?", (player, midnight)).fetchone()[0]


def _ok(message: str, say: list[str] | None = None) -> dict:
    return {"ok": True, "message": message, **({"say": say} if say else {})}


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


def _count_name(item: str, count: int) -> str:
    return f"{count} {item.replace('_', ' ')}"


class AdventureMaster:
    def __init__(self, book: AdventureBook, store: AdventureStore, game: Game,
                 call: Callable[[str], str] = lambda n: n, rng: random.Random | None = None,
                 compose: Callable[[dict[str, str]], Awaitable[dict | None]] | None = None,
                 remix_chance: float = REMIX_CHANCE, trips: Trips | None = None):
        self._trips = trips or Trips(game)
        self._book, self._store, self._game, self._call = book, store, game, call
        self._rng = rng or random.Random()
        self._compose, self._remix_chance = compose, remix_chance
        self._ready: Adventure | None = None  # a made-up adventure waiting to be used
        self._seen: dict[tuple[int, int], int] = {}  # (adventure id, step) -> last progress seen by poll

    async def setup(self) -> None:
        mobs = {s.challenge.mob for a in self._book.adventures.values() for s in a.steps if s.challenge.kind == "defeat"}
        for mob in sorted(mobs):
            await self._game.ensure_objective(kill_objective(mob), f"minecraft.killed:minecraft.{mob}")
        await self._game.ensure_objective(FISH_OBJECTIVE, "minecraft.custom:minecraft.fish_caught")

    async def prepare(self, tries: int = 3) -> bool:
        """Have the model make up an adventure ahead of time (it takes several seconds), so starting
        one stays instant. Keeps it only if it passes every check."""
        if self._compose is None or self._ready is not None:
            return self._ready is not None
        choices = remix_choices(self._book.challenges)
        for _ in range(tries):
            try:
                raw = await self._compose(choices)
                if raw is None:
                    continue
                self._ready = remix_from(raw, self._book.challenges, f"remix_{int(time.time())}")
                log.info("made up an adventure: %s", self._ready.title)
                return True
            except ValueError as e:
                log.info("made-up adventure rejected: %s", e)
            except Exception:
                log.exception("making up an adventure failed")
                return False
        return False

    def step_of(self, player: str) -> Challenge | None:
        """The current step of the player's adventure (the buddy scouts and spares mobs for it)."""
        row = self._store.active_for(player)
        if row is None:
            return None
        adventure = Adventure.from_json(row["definition"])
        return adventure.steps[row["step"]].challenge if row["step"] < len(adventure.steps) else None

    def destination(self, player: str, target: str) -> tuple[int, int] | None:
        """Where the player's adventure is taking them, if this step is a trip to this kind of place."""
        row = self._store.active_for(player)
        return (row["tx"], row["tz"]) if row and row["target"] == target and row["tx"] is not None else None

    def _party(self, adventure_id: int) -> str:
        return " and ".join(self._call(m["player"]) for m in self._store.members(adventure_id))

    # ---- tools ----

    async def start(self, player: str, adventure: Adventure | None = None) -> dict:
        """Start an adventure with the player as leader: the given one, or a random one from the book."""
        who = self._call(player)
        if (row := self._store.active_for(player)) is not None:
            current = Adventure.from_json(row["definition"])
            return _fail(f"{who} is already on the adventure '{current.title}' (step {row['step'] + 1} of "
                         f"{len(current.steps)}). They can finish it or leave it first")
        if adventure is not None:
            options = [adventure]
        else:
            recent = set(self._store.recent_keys(player))
            options = [a for a in self._book.adventures.values() if a.key not in recent] or list(self._book.adventures.values())
            self._rng.shuffle(options)
            if self._ready is not None and self._rng.random() < self._remix_chance:
                options.insert(0, self._ready)  # hand-written ones are the fallback if it can't start here
        online = set(await self._game.online())
        for option in options:
            adventure_id = self._store.create(option, player)
            begun = await self._begin(adventure_id, option, 0, online)
            if begun is not None:
                adventure = option
                if option is self._ready:
                    self._ready = None  # used up: the brain makes another one in the background
                break
            self._store.finish(adventure_id, "abandoned")
        else:
            return _fail(f"couldn't set up a good adventure for {who} right here")
        step, extra = begun
        prize = ("a special reward for everyone in the party at the end" if self._store.rewarded_today(player) == 0
                 else "no reward today (one rewarded adventure a day), but the story still counts")
        message = (f"{who} started the adventure '{adventure.title}' ({len(adventure.steps)} steps): {adventure.intro} "
                   f"Step {step + 1}: {adventure.steps[step].challenge.title}. {extra} At the end: {prize}. "
                   f"Friends can join if {who} asks Steve to add them")
        say = [f"Adventure for {who}: {adventure.title}! {adventure.intro}", self._step_line(adventure, step, extra)]
        return _ok(message, say)

    async def status(self, player: str) -> dict:
        who = self._call(player)
        row = self._store.active_for(player)
        if row is None:
            return _fail(f"{who} isn't on an adventure; they can ask Steve to start one")
        adventure = Adventure.from_json(row["definition"])
        c = adventure.steps[row["step"]].challenge
        progress = await self._progress(row, c, set(await self._game.online()))
        status = progress.extra if c.goal == 1 and progress.extra else f"progress {progress.done} of {progress.goal}"
        party = self._party(row["id"])
        return _ok(f"The adventure '{adventure.title}' ({party}): step {row['step'] + 1} of {len(adventure.steps)}, "
                   f"{c.title}. {status}. Tip: {c.tip}",
                   [f"{adventure.title}, step {row['step'] + 1} of {len(adventure.steps)}: {c.title}. "
                    f"{status[0].upper()}{status[1:]}."[:SAY_MAX]])

    async def invite(self, player: str, guest: str) -> dict:
        who, them = self._call(player), self._call(guest)
        row = self._store.active_for(player)
        if row is None:
            return _fail(f"{who} isn't on an adventure yet; start one first, then invite friends")
        if guest == player:
            return _fail(f"{who} is already in the adventure")
        if (theirs := self._store.active_for(guest)) is not None:
            if theirs["id"] == row["id"]:
                return _fail(f"{them} is already in this adventure")
            return _fail(f"{them} is on another adventure; they need to leave it first")
        adventure = Adventure.from_json(row["definition"])
        c = adventure.steps[row["step"]].challenge
        self._store.join(row["id"], guest, await self._baseline(guest, c))
        return _ok(f"{them} joined the adventure '{adventure.title}' with {who}; everyone's progress counts",
                   [f"{them} joined the adventure: {adventure.title}! Now on step {row['step'] + 1}: {c.title}."])

    async def leave(self, player: str) -> dict:
        who = self._call(player)
        row = self._store.active_for(player)
        if row is None:
            return _fail(f"{who} isn't on an adventure")
        title = Adventure.from_json(row["definition"]).title
        self._store.leave(row["id"], player)
        left = self._store.members(row["id"])
        if not left:
            self._store.finish(row["id"], "abandoned")
            return _ok(f"{who} left the adventure '{title}', so it's over for now; they can start a new one any time")
        if row["leader"] == player:
            self._store.set_leader(row["id"], left[0]["player"])
        return _ok(f"{who} left the adventure '{title}'; {self._party(row['id'])} can carry on")

    # ---- polling ----

    async def poll(self, online: set[str]) -> list[Event]:
        events = []
        for player in sorted(online):
            for owed in self._store.owed(player):
                item, _, count = owed["reward"].rpartition(":")
                if await self._game.give(player, item, int(count)):
                    self._store.mark_rewarded(owed["adventure"], player)
                    got = _count_name(item, int(count))
                    events.append(Event(player, "adventure", f"{self._call(player)} got their adventure reward: {got}",
                                        f"Adventure reward for {self._call(player)}: {got}!"))
        for adventure_id in self._store.active_ids():
            row = self._store.get(adventure_id)
            members = [m["player"] for m in self._store.members(adventure_id)]
            here = [m for m in members if m in online]
            if not here:
                continue
            try:
                adventure = Adventure.from_json(row["definition"])
                c = adventure.steps[row["step"]].challenge
                if c.kind in ("structure", "biome") and row["tx"] is None:
                    continue  # just started: still picking where to go
                progress = await self._progress(row, c, online)
                speaker = row["leader"] if row["leader"] in online else here[0]
                if progress.complete:
                    events.append(await self._advance(row, adventure, speaker, online))
                    continue
                cheer = self._cheer(row, c, progress)
                if progress.detour:
                    events.append(Event(speaker, "detour", progress.extra, f"{progress.extra}."))
                elif cheer is not None:
                    events.append(Event(speaker, "progress", cheer))
            except Exception:
                log.exception("checking adventure %s failed", adventure_id)
        return events

    def _cheer(self, row: sqlite3.Row, c: Challenge, p: Progress) -> str | None:
        key = (row["id"], row["step"])
        party = self._party(row["id"])
        if p.distance is not None:
            level = sum(p.distance < band for band in DISTANCE_BANDS)
            before = self._seen.setdefault(key, level)
            self._seen[key] = max(before, level)
            return f"{party} are getting closer on '{c.title}': {p.extra}" if level > before else None
        before = self._seen.setdefault(key, p.done)
        self._seen[key] = max(before, p.done)
        return (f"Adventure progress for {party} on '{c.title}': {p.done} of {p.goal} done, {p.goal - p.done} to go"
                if p.done > before else None)

    async def _advance(self, row: sqlite3.Row, adventure: Adventure, speaker: str, online: set[str]) -> Event:
        adventure_id, done = row["id"], row["step"]
        party = self._party(adventure_id)
        finished = adventure.steps[done].challenge.title
        nxt = done + 1
        while nxt < len(adventure.steps):
            begun = await self._begin(adventure_id, adventure, nxt, online)
            if begun is not None:
                step, extra = begun
                return Event(speaker, "adventure",
                             f"{party} finished step {done + 1} of '{adventure.title}' ({finished}). "
                             f"Next, step {step + 1}: {adventure.steps[step].challenge.title}",
                             "\n".join([f"Step {done + 1} done: {finished}!", self._step_line(adventure, step, extra)]))
            nxt += 1  # a trip that can't be set up from here (too far, nobody in the Overworld): skip it
        return await self._complete(adventure_id, adventure, speaker, online)

    async def _complete(self, adventure_id: int, adventure: Adventure, speaker: str, online: set[str]) -> Event:
        party = self._party(adventure_id)
        members = [m["player"] for m in self._store.members(adventure_id)]
        item, count = self._rng.choice(self._book.rewards)
        prize = _count_name(item, count)
        lucky = [m for m in members if self._store.rewarded_today(m) == 0]
        for member in lucky:
            self._store.owe(adventure_id, member, f"{item}:{count}")
        self._store.finish(adventure_id, "done")
        for member in lucky:
            if member in online and await self._game.give(member, item, count):
                self._store.mark_rewarded(adventure_id, member)
        message = f"{party} completed the adventure '{adventure.title}'! {adventure.outro}"
        say = [f"Adventure complete: {adventure.title}! {adventure.outro}"]
        if lucky:
            names = "everyone" if len(lucky) == len(members) else " and ".join(self._call(m) for m in lucky)
            message += f" Reward for {names}: {prize}."
            say.append(f"Reward for {names}: {prize}!")
            if any(m not in online for m in lucky):
                message += " Anyone offline gets theirs when they come back."
        else:
            message += " No reward this time: one rewarded adventure a day."
            say.append("No reward left today, come back tomorrow!")
        return Event(speaker, "adventure", message, "\n".join(say))

    # ---- internals ----

    def _step_line(self, adventure: Adventure, step: int, extra: str) -> str:
        c = adventure.steps[step]
        line = f"Step {step + 1} of {len(adventure.steps)}: {c.story} Goal: {c.challenge.title}."
        tip = f" {extra}." if extra else f" Tip: {c.challenge.tip}"
        return (line + tip if len(line + tip) <= SAY_MAX else line)[:SAY_MAX]

    async def _baseline(self, player: str, c: Challenge) -> int:
        if c.kind == "defeat":
            return await self._game.score(player, kill_objective(c.mob))
        if c.kind == "fish":
            return await self._game.score(player, FISH_OBJECTIVE)
        return 0

    async def _begin(self, adventure_id: int, adventure: Adventure, step: int, online: set[str]) -> tuple[int, str] | None:
        """Set up a step: score baselines for every member, or a destination for a trip.
        Returns (step, extra text) or None if this step can't be done from here."""
        c = adventure.steps[step].challenge
        members = [m["player"] for m in self._store.members(adventure_id)]
        for member in members:
            self._store.set_baseline(adventure_id, member, await self._baseline(member, c))
        if c.kind not in ("structure", "biome"):
            self._store.set_step(adventure_id, step)
            self._seen[(adventure_id, step)] = 0  # so the very first catch or kill gets a cheer
            return step, ""
        for member in (m for m in members if m in online):
            if await self._game.dimension(member) != "overworld":
                continue
            pos = await self._game.position(member)
            if pos is None:
                continue
            targets = [c.target] if c.kind == "structure" else self._rng.sample(list(c.targets), len(c.targets))
            for target in targets:
                if c.kind == "biome" and await self._game.in_biome(member, target):
                    continue
                found = (await self._trips.find(member, target, pos) if c.kind == "structure"
                         else await self._game.locate_biome(member, target))
                if found and found.distance <= MAX_TRAVEL:
                    self._store.set_step(adventure_id, step, target, found.x, found.z)
                    where = f"{found.distance} blocks {compass(found.x - pos[0], found.z - pos[2])} of {self._call(member)}"
                    return step, f"The {_place(target)} is about {where}"
            return None
        return None

    async def _progress(self, row: sqlite3.Row, c: Challenge, online: set[str]) -> Progress:
        members = self._store.members(row["id"])
        here = [m["player"] for m in members if m["player"] in online]
        if c.kind == "collect":
            best = 0
            for member in here:
                inventory = await self._game.inventory(member)
                worn = await self._game.equipment(member)
                best = max(best, sum(n for k, n in inventory.items() if c.counts(k)) + sum(1 for k in worn.values() if c.counts(k)))
            return Progress(min(best, c.goal), c.goal)
        if c.kind in ("defeat", "fish"):
            total = 0
            for m in members:
                total += max(0, await self._baseline(m["player"], c) - m["baseline"])
            return Progress(min(total, c.goal), c.goal)
        tx, tz = row["tx"], row["tz"]
        if tx is None:
            return Progress(0, 1, "Steve is still working out where to go")
        going: list[tuple[float, str, tuple[float, float, float]]] = []
        for member in here:
            if await self._game.dimension(member) == "overworld" and (pos := await self._game.position(member)):
                going.append((math.dist((pos[0], pos[2]), (tx, tz)), member, pos))
        if not going:
            return Progress(0, 1, "Someone needs to be in the Overworld for this one")
        going.sort()
        detour = False
        for n, (_, member, pos) in enumerate(going):
            if c.kind == "biome":
                if await self._game.in_biome(member, row["target"]):
                    return Progress(1, 1)
                continue
            if closer := await self._trips.closer(("adventure", row["id"], row["step"], member), member,
                                                  str(row["target"]), pos, tx, tz, leading=n == 0):
                if self._store.retarget(row["id"], row["step"], *closer):
                    (tx, tz), detour = closer, True
            if math.dist((pos[0], pos[2]), (tx, tz)) <= ARRIVED:
                self._trips.arrived(row["target"], tx, tz)
                return Progress(1, 1)
        _, member, pos = going[0]  # the closest of the party
        dx, dz = tx - pos[0], tz - pos[2]
        distance, place = round(math.hypot(dx, dz)), _place(str(row["target"]))
        where = f"about {distance} blocks {compass(dx, dz)} of {self._call(member)}"
        if detour:
            return Progress(0, 1, f"There's a closer {place} now, so head there instead: it's {where}", distance, detour=True)
        return Progress(0, 1, f"The {place} is {where}", distance)
