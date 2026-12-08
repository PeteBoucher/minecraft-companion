"""Parsing is tested against real Minecraft 26.3 RCON output captured on 2026-12-01."""

import math

from brain.game import (ALL_BIOMES, BIOMES, DRY_BIOMES, NAME_RE, SNOWY_BIOMES, STRUCTURES, compass, parse_death,
                        parse_dimension, parse_equipment, parse_held, parse_health, parse_inventory, parse_list,
                        parse_locate, parse_pos, sleep_percentage)

REAL = {
    "list": "There are 2 of a max of 20 players online: Steve, BuilderAlex",
    "list_empty": "There are 0 of a max of 20 players online: ",
    "pos": "Steve has the following entity data: [-106.32131105928103d, 66.0d, -691.5d]",
    "dim": 'Steve has the following entity data: "minecraft:overworld"',
    "inv": 'Steve has the following entity data: [{count: 7, Slot: 0b, id: "minecraft:torch"}, '
           '{count: 3, Slot: 1b, id: "minecraft:iron_ingot"}, {count: 1, Slot: 2b, id: "minecraft:diamond_pickaxe"}]',
    "village": "The nearest #minecraft:village (minecraft:village_taiga) is at [-1808, ~, 304] (1971 blocks away)",
    "biome": "The nearest minecraft:cherry_grove is at [565, 130, -1716] (1226 blocks away)",
}


def test_parse_list():
    assert parse_list(REAL["list"]) == ["Steve", "BuilderAlex"]
    assert parse_list(REAL["list_empty"]) == []


def test_parse_pos_and_dimension():
    assert parse_pos(REAL["pos"]) == (-106.32131105928103, 66.0, -691.5)
    assert parse_pos("No entity was found") is None
    assert parse_dimension(REAL["dim"]) == "overworld"


def test_parse_inventory_sums_stacks():
    assert parse_inventory(REAL["inv"]) == {"torch": 7, "iron_ingot": 3, "diamond_pickaxe": 1}
    two_stacks = '[{count: 64, Slot: 0b, id: "minecraft:dirt"}, {count: 10, Slot: 5b, id: "minecraft:dirt"}]'
    assert parse_inventory(two_stacks) == {"dirt": 74}
    assert parse_inventory("Steve has the following entity data: []") == {}


def test_parse_locate_structure_and_biome():
    found = parse_locate(REAL["village"])
    assert (found.x, found.z, found.distance) == (-1808, 304, 1971)
    found = parse_locate(REAL["biome"])
    assert (found.x, found.z, found.distance) == (565, -1716, 1226)
    assert parse_locate("") is None  # what `execute ... run locate` returns when nothing is found


def test_compass_uses_minecraft_axes():
    assert compass(0, -100) == "north"
    assert compass(100, 0) == "east"
    assert compass(0, 100) == "south"
    assert compass(-100, 0) == "west"
    assert compass(-1700, 1000) == "south-west"
    assert compass(0.2, 0.3) == "right here"


def test_name_guard_rejects_command_injection():
    assert NAME_RE.match("BuilderAlex") and NAME_RE.match(".CraftySam")
    for bad in ["@a", "Steve run kill @e", "x;stop", "", "a" * 17, "Sam Pos"]:
        assert not NAME_RE.match(bad)


def test_allow_lists_have_valid_dimensions():
    dims = {"overworld", "the_nether", "the_end"}
    assert all(dim in dims for _, dim in STRUCTURES.values())
    assert set(BIOMES.values()) <= dims


# Real 26.3 output: a worn pickaxe and an enchanted sword carry nested components.
WORN_AND_ENCHANTED = (
    'Steve has the following entity data: [{components: {"minecraft:damage": 50}, count: 1, Slot: 0b, '
    'id: "minecraft:iron_pickaxe"}, {components: {"minecraft:enchantments": {"minecraft:sharpness": 3}}, '
    'count: 1, Slot: 1b, id: "minecraft:diamond_sword"}, {count: 12, Slot: 2b, id: "minecraft:torch"}]'
)


def test_parse_inventory_keeps_worn_and_enchanted_items():
    assert parse_inventory(WORN_AND_ENCHANTED) == {"iron_pickaxe": 1, "diamond_sword": 1, "torch": 12}


def test_parse_held_and_equipment():
    assert parse_held('Steve has the following entity data: {count: 1, id: "minecraft:diamond_sword"}') == "diamond_sword"
    assert parse_held('X has the following entity data: {components: {"minecraft:damage": 5}, count: 1, id: "minecraft:iron_axe"}') == "iron_axe"
    assert parse_held("Found no elements matching SelectedItem") is None
    assert parse_equipment('Steve has the following entity data: {head: {count: 1, id: "minecraft:iron_helmet"}, '
                           'offhand: {count: 1, id: "minecraft:shield"}}') == {"head": "iron_helmet", "offhand": "shield"}
    enchanted = ('X has the following entity data: {chest: {components: {"minecraft:enchantments": '
                 '{"minecraft:protection": 2}}, count: 1, id: "minecraft:diamond_chestplate"}, feet: {count: 1, id: "minecraft:iron_boots"}}')
    assert parse_equipment(enchanted) == {"chest": "diamond_chestplate", "feet": "iron_boots"}
    assert parse_equipment("Found no elements matching equipment") == {}


def test_sleep_percentage_needs_exactly_all_humans():
    def needed(players, pct):  # the server's rule
        return max(1, math.ceil(players * pct / 100))

    for humans in range(1, 21):  # server max is 20
        assert needed(humans + 1, sleep_percentage(humans)) == humans  # Steve online and awake
    for humans in range(1, 10):  # a stale value is harmless for small groups (reset on disconnect anyway)
        assert needed(humans, sleep_percentage(humans)) == humans
    assert sleep_percentage(0) == 100


def test_parse_health_and_death():  # captured 2026-12-02
    assert parse_health("BuilderAlex has the following entity data: 20.0f") == 20.0
    assert parse_health("No entity was found") is None
    out = 'qbuddyprobe7 has the following entity data: {pos: [I; -110, 66, -686], dimension: "minecraft:overworld"}'
    assert parse_death(out) == ("overworld", -110, 66, -686)
    assert parse_death("Found no elements matching LastDeathLocation") is None


def test_biome_tables_agree():
    assert set(BIOMES) <= set(ALL_BIOMES)
    assert (DRY_BIOMES | SNOWY_BIOMES) <= set(ALL_BIOMES) and not DRY_BIOMES & SNOWY_BIOMES


def test_describe_sky():
    from brain.game import describe_sky
    noon_rain = describe_sky(6000, True, False, "plains")
    assert noon_rain.startswith("It's around noon. About 6 minutes of daylight left") and "grey, not sunny" in noon_rain
    assert "about 1450 blocks" in noon_rain  # 7000 ticks = 5.8 minutes
    dusk = describe_sky(11500, False, False, "plains")
    assert "sun sets soon" in dusk and "About 1 minute of daylight" in dusk and "Beds work" not in dusk
    night = describe_sky(15000, True, False, "snowy_taiga")
    assert "Monsters are out; morning comes in about 7 minutes" in night and "snowing" in night and "Beds work" in night
    assert "dry here" in describe_sky(3000, True, False, "desert")
    storm = describe_sky(3000, True, True, "forest")
    assert "thunderstorm" in storm and "Beds work" in storm
    assert "About 11 minutes of daylight" in describe_sky(23500, False, False, None)  # sunrise counts as day


def test_steve_snacks_only_when_he_stops_healing():
    import asyncio
    from brain.game import Game

    class Rcon:
        def __init__(self, food):
            self.food, self.sent = food, []

        async def command(self, c):
            self.sent.append(c)
            return f"Steve has the following entity data: {self.food}" if c.endswith("foodLevel") else ""

    hungry, full = Rcon(17), Rcon(18)
    assert asyncio.run(Game(hungry, "Steve").feed_bot()) is True
    assert hungry.sent[-1] == "effect give Steve minecraft:saturation 1 0 true"
    assert asyncio.run(Game(full, "Steve").feed_bot()) is False and len(full.sent) == 1


def test_hmm_plays_a_villager_sound_at_steve():
    import asyncio
    from brain.game import Game

    class Rcon:
        sent: list = []

        async def command(self, c):
            self.sent.append(c)
            return ""

    rcon = Rcon()
    asyncio.run(Game(rcon, "Steve").hmm())
    assert rcon.sent == ["execute at Steve run playsound minecraft:entity.villager.ambient neutral @a ~ ~ ~ 1 1"]


def test_make_bot_mortal_clears_the_old_immunity():
    import asyncio
    from brain.game import Game

    class Rcon:
        def __init__(self):
            self.sent = []

        async def command(self, c):
            self.sent.append(c)
            return ""

    rcon = Rcon()
    asyncio.run(Game(rcon, "Steve").make_bot_mortal())
    assert rcon.sent == [f"effect clear Steve minecraft:{e}" for e in ("resistance", "saturation", "fire_resistance")]
    assert not any("effect give" in c for c in rcon.sent)


def test_spectating_asks_the_server_about_that_player():
    import asyncio
    from brain.game import Game

    class Rcon:
        def __init__(self, reply):
            self.reply, self.sent = reply, []

        async def command(self, c):
            self.sent.append(c)
            return self.reply

    watching, playing = Rcon("Test passed"), Rcon("Test failed")
    assert asyncio.run(Game(watching, "Steve").spectating(".Sam")) is True
    assert watching.sent == ["execute if entity @a[name=.Sam,gamemode=spectator]"]
    assert asyncio.run(Game(playing, "Steve").spectating("BuilderAlex")) is False


def test_rename_bot_adopts_the_real_in_game_name():
    from brain.game import Game

    game = Game(None, "Steve")
    assert game.rename_bot("SteveBot") is True and game.bot_name == "SteveBot"
    assert game.rename_bot("SteveBot") is False
    assert game.rename_bot("not a name!") is False and game.bot_name == "SteveBot"
