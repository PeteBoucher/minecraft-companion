"""Facts about the world, read over RCON.

Every player name is checked against NAME_RE and the online list before it goes
into a command, and structures/biomes only come from the allow-lists below, so
nothing the model writes is ever pasted into a command as-is.
"""

import asyncio
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

ID_RE = re.compile(r"^[a-z0-9_]{1,64}$")  # item, mob and objective ids from our own YAML
SLOT_RE = re.compile(r"^(armor\.(head|chest|legs|feet)|weapon\.(mainhand|offhand))$")
NAME_RE = re.compile(r"^\.?[A-Za-z0-9_]{1,16}$")  # Java names, plus Floodgate's "." prefix for Bedrock

# name the model uses -> (locate argument, dimension it generates in)
STRUCTURES = {
    "village": ("#minecraft:village", "overworld"),
    "mineshaft": ("#minecraft:mineshaft", "overworld"),
    "ruined_portal": ("#minecraft:ruined_portal", "overworld"),
    "shipwreck": ("#minecraft:shipwreck", "overworld"),
    "ocean_ruin": ("#minecraft:ocean_ruin", "overworld"),
    "desert_pyramid": ("minecraft:desert_pyramid", "overworld"),
    "jungle_pyramid": ("minecraft:jungle_pyramid", "overworld"),
    "igloo": ("minecraft:igloo", "overworld"),
    "swamp_hut": ("minecraft:swamp_hut", "overworld"),
    "pillager_outpost": ("minecraft:pillager_outpost", "overworld"),
    "trial_chambers": ("minecraft:trial_chambers", "overworld"),
    "trail_ruins": ("minecraft:trail_ruins", "overworld"),
    "ancient_city": ("minecraft:ancient_city", "overworld"),
    "ocean_monument": ("minecraft:monument", "overworld"),
    "woodland_mansion": ("minecraft:mansion", "overworld"),
    "stronghold": ("minecraft:stronghold", "overworld"),
    "nether_fortress": ("minecraft:fortress", "the_nether"),
    "bastion_remnant": ("minecraft:bastion_remnant", "the_nether"),
    "end_city": ("minecraft:end_city", "the_end"),
}

BIOMES = {
    "plains": "overworld", "sunflower_plains": "overworld", "forest": "overworld",
    "flower_forest": "overworld", "birch_forest": "overworld", "dark_forest": "overworld",
    "pale_garden": "overworld", "taiga": "overworld", "snowy_plains": "overworld",
    "ice_spikes": "overworld", "desert": "overworld", "savanna": "overworld",
    "badlands": "overworld", "jungle": "overworld", "bamboo_jungle": "overworld",
    "swamp": "overworld", "mangrove_swamp": "overworld", "mushroom_fields": "overworld",
    "cherry_grove": "overworld", "meadow": "overworld", "stony_peaks": "overworld",
    "beach": "overworld", "warm_ocean": "overworld", "lush_caves": "overworld",
    "dripstone_caves": "overworld", "deep_dark": "overworld",
    "crimson_forest": "the_nether", "warped_forest": "the_nether",
    "soul_sand_valley": "the_nether", "basalt_deltas": "the_nether",
}

# Every biome in the 26.3 server jar (data/minecraft/worldgen/biome), for working out where a player is.
ALL_BIOMES = (
    "badlands bamboo_jungle basalt_deltas beach birch_forest cherry_grove cold_ocean crimson_forest "
    "dappled_forest dark_forest deep_cold_ocean deep_dark deep_frozen_ocean deep_lukewarm_ocean deep_ocean "
    "desert dripstone_caves end_barrens end_highlands end_midlands eroded_badlands flower_forest forest "
    "frozen_ocean frozen_peaks frozen_river grove ice_spikes jagged_peaks jungle lukewarm_ocean lush_caves "
    "mangrove_swamp meadow mushroom_fields nether_wastes ocean old_growth_birch_forest old_growth_pine_taiga "
    "old_growth_spruce_taiga pale_garden plains river savanna savanna_plateau small_end_islands snowy_beach "
    "snowy_plains snowy_slopes snowy_taiga soul_sand_valley sparse_jungle stony_peaks stony_shore sulfur_caves "
    "sunflower_plains swamp taiga the_end the_void warm_ocean warped_forest windswept_forest "
    "windswept_gravelly_hills windswept_hills windswept_savanna wooded_badlands"
).split()
# From the same files: has_precipitation false, or temperature under 0.15 (snow instead of rain).
DRY_BIOMES = frozenset(
    "badlands basalt_deltas crimson_forest desert end_barrens end_highlands end_midlands eroded_badlands "
    "nether_wastes savanna savanna_plateau small_end_islands soul_sand_valley the_end the_void warped_forest "
    "windswept_savanna wooded_badlands".split())
SNOWY_BIOMES = frozenset(
    "frozen_ocean frozen_peaks frozen_river grove ice_spikes jagged_peaks snowy_beach snowy_plains "
    "snowy_slopes snowy_taiga".split())

GEAR_SUFFIXES = ("_sword", "_axe", "_pickaxe", "_shovel", "_hoe", "_spear")
GEAR_ITEMS = {"bow", "crossbow", "trident", "mace", "shield", "fishing_rod", "shears", "flint_and_steel", "brush", "spyglass"}
ARMOUR_SUFFIXES = ("_helmet", "_chestplate", "_leggings", "_boots")


def is_valuable(item_id: str) -> bool:
    """Tools, weapons and armour: things a player would want back right away if Steve picked them up."""
    return item_id.endswith(GEAR_SUFFIXES + ARMOUR_SUFFIXES) or item_id in GEAR_ITEMS


@dataclass(frozen=True)
class Slot:
    slot: int  # 0-8 hotbar, 9-35 main inventory (same numbers as container.N)
    item: str
    count: int
    special: bool  # has components: damage, enchantments, a custom name...


FED = 18  # Minecraft players heal on their own at 18+ food

# Where Steve lands when he teleports to a player (local coords: ^left ^up ^forward): behind,
# beside, further behind, then in front.
NEXT_TO = ("^ ^ ^-2", "^2 ^ ^", "^-2 ^ ^", "^ ^ ^-3", "^ ^ ^2")
# Feet and head in air/grass/water (not lava or fire), standing on something solid.
ROOM_TO_STAND = ("if block ~ ~ ~ #minecraft:replaceable unless block ~ ~ ~ minecraft:lava unless block ~ ~ ~ #minecraft:fire "
                 "if block ~ ~1 ~ #minecraft:replaceable unless block ~ ~1 ~ minecraft:lava "
                 "unless block ~ ~-1 ~ #minecraft:replaceable")

VILLAGE_REACH = 64  # blocks each way from a village's locate point to count villagers in
VILLAGE_TRIES = 32  # looks, a quarter of a second apart, before giving up on its chunks loading
VILLAGE_SETTLE = 6  # looks after the chunks have loaded, for the villagers to load too
SLOW_CHUNK_S = 0.03  # a chunk that takes longer than this to load is probably being generated...
CATCH_UP = 2  # ...so leave the server this many times as long to catch up before the next one
COUNT_EVERY = 9  # chunks loaded between counts, so a lively village needn't be loaded to its edges
FORCELOAD = "execute in minecraft:overworld run forceload"
BORROWED_FILE = Path(__file__).resolve().parent.parent / "data" / "borrowed_chunks.json"

DIMENSION_NAMES = {"overworld": "the Overworld", "the_nether": "the Nether", "the_end": "the End"}


class CommandRunner(Protocol):
    async def command(self, command: str) -> str: ...


@dataclass(frozen=True)
class Found:
    x: int
    z: int
    distance: int


# ---- parsing (pure, unit-tested against real 26.3 output) ----

def parse_list(output: str) -> list[str]:
    _, _, names = output.partition(":")
    return [n.strip() for n in names.split(",") if n.strip()]


def parse_pos(output: str) -> tuple[float, float, float] | None:
    m = re.search(r"\[(-?[\d.]+)d, (-?[\d.]+)d, (-?[\d.]+)d\]", output)
    return (float(m[1]), float(m[2]), float(m[3])) if m else None


def parse_dimension(output: str) -> str | None:
    m = re.search(r'"minecraft:(\w+)"', output)
    return m[1] if m else None


# Where the other half of a double chest is, by which half this is and the way it faces.
CHEST_PARTNER = {
    "left": {"north": (1, 0), "east": (0, 1), "south": (-1, 0), "west": (0, -1)},  # clockwise
    "right": {"north": (-1, 0), "east": (0, -1), "south": (1, 0), "west": (0, 1)},  # anticlockwise
}


def _top_level_dicts(snbt: str) -> list[str]:
    """Split an SNBT value into its top-level {...} items, with any nested {...} removed.

    Worn or enchanted items carry nested data ({components: {"minecraft:damage": 50}, ...});
    a flat regex skipped those items entirely, which hid players' tools and weapons.
    """
    items, depth, start, keep = [], 0, 0, []
    for i, ch in enumerate(snbt):
        if ch == "{":
            depth += 1
            if depth == 1:
                start, keep = i, []
            elif depth == 2:
                keep.append(snbt[start:i])
        elif ch == "}" and depth:
            depth -= 1
            if depth == 1:
                start = i + 1
            elif depth == 0:
                keep.append(snbt[start:i + 1])
                items.append("".join(keep))
    return items


def _item_id(snbt_item: str) -> str | None:
    m = re.search(r'\bid: "minecraft:(\w+)"', snbt_item)
    return m[1] if m else None


def parse_inventory(output: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in _top_level_dicts(output):
        item_id = _item_id(item)
        count = re.search(r"\bcount: (\d+)", item)
        if item_id:
            counts[item_id] = counts.get(item_id, 0) + (int(count[1]) if count else 1)
    return counts


def parse_slots(output: str) -> list[Slot]:
    slots = []
    for item in _top_level_dicts(output):
        item_id, slot = _item_id(item), re.search(r"\bSlot: (\d+)b", item)
        count = re.search(r"\bcount: (\d+)", item)
        if item_id and slot:
            slots.append(Slot(int(slot[1]), item_id, int(count[1]) if count else 1, "components:" in item))
    return slots


def parse_held(output: str) -> str | None:
    """`data get entity P SelectedItem` -> item id, or None for an empty hand."""
    items = _top_level_dicts(output)
    return _item_id(items[0]) if items else None


def parse_equipment(output: str) -> dict[str, str]:
    """`data get entity P equipment` -> {"head": "iron_helmet", "offhand": "shield", ...}."""
    _, _, body = output.partition("{")
    slots: dict[str, str] = {}
    for m in re.finditer(r"(\w+): \{", body):
        prefix = body[: m.start()]
        if prefix.count("{") == prefix.count("}"):  # a top-level slot key, not one nested in components
            item = _top_level_dicts(body[m.end() - 1:])
            if item and (item_id := _item_id(item[0])):
                slots[m[1]] = item_id
    return slots


def parse_locate(output: str) -> Found | None:
    """'The nearest ... is at [x, y|~, z] (N blocks away)'. Empty output means nothing found."""
    m = re.search(r"is at \[(-?\d+), (?:-?\d+|~), (-?\d+)\] \((\d+) blocks away\)", output)
    return Found(int(m[1]), int(m[2]), int(m[3])) if m else None


def parse_count(output: str) -> int:
    """'Test passed. Count: 3' -> 3. 'Test failed' -> 0."""
    m = re.search(r"count: (\d+)", output, re.IGNORECASE)
    return int(m[1]) if m else 0


def parse_health(output: str) -> float | None:
    """'Sam has the following entity data: 20.0f' -> 20.0"""
    m = re.search(r"data: (-?[\d.]+)f", output)
    return float(m[1]) if m else None


def parse_death(output: str) -> tuple[str, int, int, int] | None:
    """'{pos: [I; -110, 66, -686], dimension: "minecraft:overworld"}' -> ("overworld", -110, 66, -686)"""
    pos = re.search(r"pos: \[I; (-?\d+), (-?\d+), (-?\d+)\]", output)
    dim = re.search(r'dimension: "minecraft:(\w+)"', output)
    return (dim[1], int(pos[1]), int(pos[2]), int(pos[3])) if pos and dim else None


def parse_score(output: str) -> int | None:
    """'Sam has 3 [q_zombie]' -> 3. 'Can't get value ... none is set' -> None (counts as 0)."""
    m = re.search(r" has (-?\d+) \[", output)
    return int(m[1]) if m else None


def sleep_percentage(humans: int) -> int:
    """players_sleeping_percentage so that all humans asleep skips the night while Steve is awake.

    The server needs max(1, ceil(players * pct / 100)) sleepers. With Steve online there are
    humans + 1 players, and floor(100 * h / (h + 1)) makes that exactly h. With Steve offline
    the same value still needs everyone for up to 9 humans; from 10 it can let one stay awake,
    so the brain resets the rule to 100 when Steve's body disconnects.
    """
    return 100 if humans <= 0 else (100 * humans) // (humans + 1)


def compass(dx: float, dz: float) -> str:
    """Compass direction for a move of (dx, dz). In Minecraft, north is -Z and east is +X."""
    if abs(dx) < 1 and abs(dz) < 1:
        return "right here"
    angle = math.degrees(math.atan2(dx, -dz)) % 360  # 0 = north, 90 = east
    names = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]
    return names[round(angle / 45) % 8]


# ---- time and weather (a Minecraft day is 24000 ticks, 20 real minutes) ----

TICKS_PER_MINUTE = 1200
DARK = 13000  # monsters start spawning
MORNING = 23000  # sunrise; they stop
BEDS_FROM = 12542  # beds work from here (or any time in a thunderstorm)
WALK_PER_MINUTE = 250  # blocks a player walks in a real minute (sprinting: about 330)


def _minutes(ticks: int) -> str:
    minutes = round(ticks / TICKS_PER_MINUTE)
    return "less than a minute" if minutes < 1 else f"about {minutes} minute{'s' if minutes > 1 else ''}"


def describe_sky(time_of_day: int, raining: bool, thunder: bool, biome: str | None = None) -> str:
    """What it's like outside, in facts Steve can use: the time of day, how long until dark or
    morning (in real minutes), whether beds work, and the weather where the player is."""
    t = time_of_day % 24000
    night = DARK <= t < MORNING
    if t >= MORNING or t < 1000:
        phase = "early morning, the sun is coming up"
    elif t < 6000:
        phase = "morning"
    elif t < 7000:
        phase = "around noon"
    elif t < 11000:
        phase = "afternoon"
    elif t < 12000:
        phase = "late afternoon, the sun sets soon"
    elif t < DARK:
        phase = "sunset, it's getting dark"
    elif t < 18000:
        phase = "night"
    elif t < 19000:
        phase = "midnight"
    else:
        phase = "late night"
    parts = [f"It's {phase}"]
    if night:
        parts.append(f"monsters are out; morning comes in {_minutes(MORNING - t)}")
    else:
        left = DARK - t if t < DARK else DARK + 24000 - t
        parts.append(f"{_minutes(left)} of daylight left before it gets dark "
                     f"(enough to walk about {round(left / TICKS_PER_MINUTE * WALK_PER_MINUTE / 50) * 50} blocks)")
    if thunder:
        parts.append("there's a thunderstorm, so monsters can come out even in daytime and lightning can strike")
    elif raining and biome in SNOWY_BIOMES:
        parts.append("it's snowing")
    elif raining and biome in DRY_BIOMES:
        parts.append("it's dry here, though it's raining in other places")
    elif raining:
        parts.append("it's raining, so it's grey, not sunny" if not night else "it's raining")
    else:
        parts.append("the sky is clear")
    if night and t >= BEDS_FROM or thunder or BEDS_FROM <= t < DARK:
        parts.append("beds work now, so sleeping skips to morning")
    return ". ".join(p[0].upper() + p[1:] for p in parts) + ". (Times are real minutes; a whole Minecraft day is 20.)"


# ---- queries ----

class Game:
    def __init__(self, rcon: CommandRunner, bot_name: str, borrowed_file: Path | None = None):
        self._rcon = rcon
        self._bot = bot_name
        self._counting = asyncio.Lock()  # one village at a time, so no count mistakes another's chunks for a player's
        self._borrowed_file = borrowed_file
        self._borrowed = self._load_borrowed()  # areas we force-loaded and haven't released yet: [x1, z1, x2, z2]

    async def spectating(self, player: str) -> bool:
        """Spectators don't count for sleeping (the server skips them), so the brain mustn't either."""
        assert NAME_RE.match(player)
        return (await self._rcon.command(f"execute if entity @a[name={player},gamemode=spectator]")).startswith("Test passed")

    async def sleeping(self, player: str) -> bool:
        """In bed: SleepTimer counts up from the moment they lie down, and is 0 awake."""
        assert NAME_RE.match(player)
        m = re.search(r"data: (\d+)s", await self._rcon.command(f"data get entity {player} SleepTimer"))
        return bool(m and int(m[1]) > 0)

    async def anyone_in_bed(self, but: str) -> bool:
        """Any player but this one in bed: one cheap selector, fine to ask every second."""
        assert NAME_RE.match(but)
        out = await self._rcon.command(f"execute if entity @a[name=!{but},nbt=!{{SleepTimer:0s}}]")
        return out.startswith("Test passed")

    async def online(self) -> list[str]:
        return parse_list(await self._rcon.command("list"))

    async def check_player(self, name: str) -> str | None:
        """The online player's exact name, or None. Guards every command that takes a name."""
        if not NAME_RE.match(name):
            return None
        return next((p for p in await self.online() if p.lower() == name.lower()), None)

    async def position(self, player: str) -> tuple[float, float, float] | None:
        return parse_pos(await self._rcon.command(f"data get entity {player} Pos"))

    async def dimension(self, player: str) -> str | None:
        return parse_dimension(await self._rcon.command(f"data get entity {player} Dimension"))

    async def inventory(self, player: str) -> dict[str, int]:
        return parse_inventory(await self._rcon.command(f"data get entity {player} Inventory"))

    async def held(self, player: str) -> str | None:
        return parse_held(await self._rcon.command(f"data get entity {player} SelectedItem"))

    async def equipment(self, player: str) -> dict[str, str]:
        return parse_equipment(await self._rcon.command(f"data get entity {player} equipment"))

    async def set_sleep_percentage(self, percent: int) -> None:
        await self._rcon.command(f"gamerule players_sleeping_percentage {int(percent)}")

    async def locate_structure(self, player: str, structure: str) -> Found | None:
        target, _ = STRUCTURES[structure]
        return parse_locate(await self._rcon.command(f"execute at {player} run locate structure {target}"))

    async def locate_structure_from(self, x: int, z: int, structure: str) -> Found | None:
        """The nearest one to a spot in the structure's own dimension, rather than to a player."""
        target, dimension = STRUCTURES[structure]
        return parse_locate(await self._rcon.command(
            f"execute in minecraft:{dimension} positioned {int(x)} 64 {int(z)} run locate structure {target}"))

    async def count_villagers(self, x: int, z: int, enough: int) -> int | None:
        """How many villagers live around x z in the Overworld (it may stop counting at `enough`); None if
        the chunks didn't load in time. Far-away chunks are force-loaded for a moment and released again:
        one at a time from the middle out, since the server stops for each one it has to generate (a whole
        village at once froze it for 4.5 seconds)."""
        async with self._counting:
            await self._release_borrowed()
            if self._borrowed:
                return None  # the last count's chunks are still loaded: don't add more
            x1, z1, x2, z2 = x - VILLAGE_REACH, z - VILLAGE_REACH, x + VILLAGE_REACH, z + VILLAGE_REACH
            reply = await self._rcon.command(f"{FORCELOAD} query")
            if "force loaded chunk" not in reply:
                log.warning("can't tell which chunks are force-loaded: %r", reply)
                return None
            already = {(int(cx), int(cz)) for cx, cz in re.findall(r"\[(-?\d+), (-?\d+)\]", reply)}
            chunks = [(cx, cz) for cx in range(x1 >> 4, (x2 >> 4) + 1) for cz in range(z1 >> 4, (z2 >> 4) + 1)]
            if already.isdisjoint(chunks):
                areas = [[x1, z1, x2, z2]]
            else:  # someone keeps some of these loaded themselves: those aren't ours to release
                areas = [[cx * 16, cz * 16, cx * 16, cz * 16] for cx, cz in chunks if (cx, cz) not in already]
            if not self._remember_borrowed(areas):  # before loading them, in case we're stopped halfway
                return None
            missing = [c for c in chunks if c not in already]
            missing.sort(key=lambda c: (c[0] - (x >> 4)) ** 2 + (c[1] - (z >> 4)) ** 2)
            try:
                for n, (cx, cz) in enumerate(missing, 1):
                    started = time.monotonic()
                    await self._rcon.command(f"{FORCELOAD} add {cx * 16} {cz * 16}")
                    if (took := time.monotonic() - started) > SLOW_CHUNK_S:
                        await asyncio.sleep(CATCH_UP * took)
                    if n % COUNT_EVERY == 0 and (villagers := await self._villagers_in(x, z)) >= enough:
                        return villagers
                return await self._count_loaded(x, z, enough)
            finally:
                await self._release_borrowed()

    async def _villagers_in(self, x: int, z: int) -> int:
        """Villagers around x z in the chunks that are loaded right now."""
        return parse_count(await self._rcon.command(
            f"execute in minecraft:overworld if entity @e[type=minecraft:villager,x={x - VILLAGE_REACH},y=-64,"
            f"z={z - VILLAGE_REACH},dx={2 * VILLAGE_REACH},dy=384,dz={2 * VILLAGE_REACH}]"))

    async def _count_loaded(self, x: int, z: int, enough: int) -> int | None:
        x1, z1, x2, z2 = x - VILLAGE_REACH, z - VILLAGE_REACH, x + VILLAGE_REACH, z + VILLAGE_REACH
        settled = 0
        for _ in range(VILLAGE_TRIES):
            villagers = await self._villagers_in(x, z)
            if villagers >= enough:
                return villagers
            loaded = True
            for cx, cz in ((x, z), (x1, z1), (x1, z2), (x2, z1), (x2, z2)):
                if "passed" not in await self._rcon.command(
                        f"execute in minecraft:overworld if loaded {cx} 64 {cz}"):
                    loaded = False
                    break
            settled = settled + 1 if loaded else 0
            if settled > VILLAGE_SETTLE:  # mobs load a moment after their chunk
                return villagers
            await asyncio.sleep(0.25)
        return None

    async def release_leftovers(self) -> None:
        """Release chunks a count left loaded because the brain or the server connection stopped halfway.
        Cheap to call often: it does nothing when there are none, or while a count is using them."""
        if self._borrowed and not self._counting.locked():
            async with self._counting:
                await self._release_borrowed()

    async def _release_borrowed(self) -> None:
        """Release our own chunks. If the server can't be reached they stay on record, to try again later."""
        if not self._borrowed:
            return
        try:
            for area in self._borrowed:
                await self._rcon.command(f"{FORCELOAD} remove {' '.join(map(str, area))}")
        except Exception as e:
            log.warning("could not release force-loaded chunks yet, will try again: %r", e)
            return
        self._remember_borrowed([])

    def _remember_borrowed(self, areas: list[list[int]]) -> bool:
        """Keep the record on disk too, so a restarted brain can release them. False if it can't be saved."""
        if self._borrowed_file:
            try:
                self._borrowed_file.parent.mkdir(parents=True, exist_ok=True)
                fresh = self._borrowed_file.with_suffix(".tmp")
                fresh.write_text(json.dumps(areas))
                fresh.replace(self._borrowed_file)  # all or nothing: never half a record
            except OSError:
                log.exception("could not save %s", self._borrowed_file)
                return False
        self._borrowed = areas
        return True

    def _load_borrowed(self) -> list[list[int]]:
        try:
            areas = json.loads(self._borrowed_file.read_text()) if self._borrowed_file else []
            return [[int(n) for n in area] for area in areas]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError):
            log.exception("could not read %s", self._borrowed_file)
            return []

    async def locate_biome(self, player: str, biome: str) -> Found | None:
        return parse_locate(await self._rcon.command(f"execute at {player} run locate biome minecraft:{biome}"))

    async def teleport_bot_to(self, player: str) -> None:
        """Teleport Steve next to the player, facing them: never right on top of them (their camera
        ends up inside his head). Tries spots behind and beside them with room to stand; falls back
        to their exact spot only when there's no room anywhere (a 1-wide tunnel)."""
        for spot in NEXT_TO:
            for dy in (0, 1, -1):
                at = f"execute at {player} rotated ~ 0 positioned {spot} positioned ~ ~{dy} ~ align xz positioned ~0.5 ~ ~0.5"
                if "passed" in await self._rcon.command(f"{at} {ROOM_TO_STAND}"):
                    await self._rcon.command(f"{at} run tp {self._bot} ~ ~ ~ facing entity {player} eyes")
                    return
        await self._rcon.command(f"tp {self._bot} {player}")

    async def teleport_bot_onto(self, x: int, y: int, z: int) -> None:
        """Teleport Steve to stand on this block (the bank a bridge starts from), or next to it if there's
        no room. (Next to a bridge's first block, he once landed down in the hollow it crossed.)"""
        at = f"execute positioned {int(x) + 0.5} {int(y) + 1} {int(z) + 0.5}"
        if "passed" in await self._rcon.command(f"{at} {ROOM_TO_STAND}"):
            await self._rcon.command(f"{at} run tp {self._bot} ~ ~ ~")
        else:
            await self.teleport_bot_near(x, y, z)

    async def teleport_bot_near(self, x: int, y: int, z: int) -> None:
        """Teleport Steve next to a block (the storage chest), somewhere he has room to stand."""
        x, y, z = int(x), int(y), int(z)
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            for dy in (0, 1, -1):
                at = f"execute positioned {x + dx + 0.5} {y + dy} {z + dz + 0.5}"
                if "passed" in await self._rcon.command(f"{at} {ROOM_TO_STAND}"):
                    await self._rcon.command(f"{at} run tp {self._bot} ~ ~ ~")
                    return
        await self._rcon.command(f"tp {self._bot} {x + 0.5} {y + 1} {z + 0.5}")

    async def make_bot_mortal(self) -> None:
        """Steve used to get infinite Resistance V, Saturation and Fire Resistance on every spawn.
        The server saves effects with the player, so an older Steve still has them: take them off,
        so he gets hurt, heals by eating (feed_bot) and can die like a player."""
        for effect in ("resistance", "saturation", "fire_resistance"):
            await self._rcon.command(f"effect clear {self._bot} minecraft:{effect}")

    # ---- challenges ----

    async def ensure_objective(self, name: str, criterion: str) -> None:
        """Create a scoreboard objective unless it exists ('already exists' is fine)."""
        assert ID_RE.match(name) and re.match(r"^[a-z0-9_.:]+$", criterion)
        await self._rcon.command(f"scoreboard objectives add {name} {criterion}")

    async def score(self, player: str, objective: str) -> int:
        assert ID_RE.match(objective)
        return parse_score(await self._rcon.command(f"scoreboard players get {player} {objective}")) or 0

    async def in_biome(self, player: str, biome: str) -> bool:
        assert biome in BIOMES
        out = await self._rcon.command(f"execute at {player} if biome ~ ~ ~ minecraft:{biome}")
        return "passed" in out

    async def biome(self, player: str, guess: str | None = None) -> str | None:
        """The biome the player stands in. Tries `guess` (usually the last one) first: one RCON call
        while they stay put, a scan of every biome (well under a second) when they've moved on."""
        for biome in ([guess] if guess in ALL_BIOMES else []) + [b for b in ALL_BIOMES if b != guess]:
            if "passed" in await self._rcon.command(f"execute at {player} if biome ~ ~ ~ minecraft:{biome}"):
                return biome
        return None

    async def bot_where(self) -> tuple[str | None, tuple[float, float, float] | None]:
        """Steve's own dimension and position."""
        return await self.dimension(self._bot), await self.position(self._bot)

    async def keep_inventory(self) -> bool:
        """'Gamerule keep_inventory is currently set to: false'"""
        return (await self._rcon.command("gamerule keep_inventory")).strip().lower().endswith("true")

    async def health(self, player: str) -> float | None:
        return parse_health(await self._rcon.command(f"data get entity {player} Health"))

    async def last_death(self, player: str) -> tuple[str, int, int, int] | None:
        return parse_death(await self._rcon.command(f"data get entity {player} LastDeathLocation"))

    async def give(self, player: str, item: str, count: int) -> bool:
        assert ID_RE.match(item)
        return (await self._rcon.command(f"give {player} minecraft:{item} {int(count)}")).startswith("Gave")

    # ---- giving back what Steve picked up ----

    async def container_items(self, x: int, y: int, z: int) -> dict[str, int] | None:
        """What's in the chest or barrel at x y z (both halves of a double chest), by item; None if
        there's no container there. Read over RCON, so Steve needn't walk there: an unloaded chunk is
        force-loaded for a moment and released again."""
        loaded: list[tuple[int, int]] = []
        try:
            here = await self._block_items(x, y, z, loaded)
            if here is None:
                return None
            counts: dict[str, int] = {}
            partner = await self._chest_partner(x, y, z)
            for slots in [here] + ([await self._block_items(*partner, loaded) or []] if partner else []):
                for slot in slots:
                    counts[slot.item] = counts.get(slot.item, 0) + slot.count
            return counts
        finally:
            for cx, cz in loaded:
                await self._rcon.command(f"forceload remove {cx} {cz}")

    async def _block_items(self, x: int, y: int, z: int, loaded: list[tuple[int, int]]) -> list[Slot] | None:
        command = f"data get block {x} {y} {z} Items"
        out = await self._rcon.command(command)
        if "not loaded" in out:
            if (await self._rcon.command(f"forceload add {x} {z}")).startswith("Marked"):
                loaded.append((x, z))  # only what we loaded is released
            for _ in range(20):
                await asyncio.sleep(0.1)
                out = await self._rcon.command(command)
                if "not loaded" not in out:
                    break
        if "has the following block data" not in out:
            return None
        return parse_slots(out)

    async def _chest_partner(self, x: int, y: int, z: int) -> tuple[int, int, int] | None:
        """The other half of a double chest: a left half's partner is clockwise of the way it faces,
        a right half's anticlockwise."""
        for kind in ("chest", "trapped_chest"):
            for side in ("left", "right"):
                if "passed" not in await self._rcon.command(f"execute if block {x} {y} {z} minecraft:{kind}[type={side}]"):
                    continue
                for facing, (dx, dz) in CHEST_PARTNER[side].items():
                    if "passed" in await self._rcon.command(
                            f"execute if block {x} {y} {z} minecraft:{kind}[facing={facing}]"):
                        return x + dx, y, z + dz
        return None

    async def bot_items(self) -> list[Slot]:
        return parse_slots(await self._rcon.command(f"data get entity {self._bot} Inventory"))

    async def bot_selected_slot(self) -> int | None:
        m = re.search(r"data: (\d+)", await self._rcon.command(f"data get entity {self._bot} SelectedItemSlot"))
        return int(m[1]) if m else None

    async def free_slots(self, player: str) -> list[int]:
        used = {s.slot for s in parse_slots(await self._rcon.command(f"data get entity {player} Inventory"))}
        return [n for n in range(36) if n not in used]

    async def move_from_bot(self, player: str, from_slot: int, to_slot: int) -> bool:
        """Copy Steve's item into an empty slot of the player's (keeping damage and enchantments,
        which /give would lose), then empty Steve's slot."""
        assert 0 <= from_slot < 36 and 0 <= to_slot < 36
        copied = await self._rcon.command(
            f"item replace entity {player} container.{to_slot} from entity {self._bot} container.{from_slot}")
        if not copied.startswith("Replaced"):
            return False
        await self._rcon.command(f"item replace entity {self._bot} container.{from_slot} with minecraft:air")
        return True

    @property
    def bot_name(self) -> str:
        return self._bot

    async def hmm(self) -> None:
        """A villager's thoughtful "hrmm" from where Steve stands (heard within about 16 blocks)."""
        await self._rcon.command(f"execute at {self._bot} run playsound minecraft:entity.villager.ambient "
                                 "neutral @a ~ ~ ~ 1 1")

    async def feed_bot(self) -> bool:
        """Steve snacks from his secret stash: when he's below 18 food (where natural healing stops),
        a moment of Saturation fills him up without touching anyone's items. True if he ate."""
        m = re.search(r"data: (\d+)", await self._rcon.command(f"data get entity {self._bot} foodLevel"))
        if not m or int(m[1]) >= FED:
            return False
        await self._rcon.command(f"effect give {self._bot} minecraft:saturation 1 0 true")
        return True

    async def give_bot_once(self, item: str) -> None:
        """Give Steve one of this item unless he already has one somewhere (never overwrites a slot)."""
        assert ID_RE.match(item)
        if not any(s.item == item for s in await self.bot_items()):
            await self._rcon.command(f"give {self._bot} minecraft:{item}")

    async def clear_bot(self, item: str) -> None:
        assert ID_RE.match(item)
        await self._rcon.command(f"clear {self._bot} minecraft:{item}")

    async def equip_bot(self, slot: str, item: str) -> None:
        assert SLOT_RE.match(slot) and ID_RE.match(item)
        await self._rcon.command(f"item replace entity {self._bot} {slot} with minecraft:{item}")
