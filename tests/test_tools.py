import asyncio

from brain.game import ROOM_TO_STAND, Game
from brain.knowledge import Knowledge
from brain.tools import Toolbox, tool_schemas


class FakeRcon:
    """Answers commands from a dict of real-looking 26.3 outputs and records what was sent."""

    def __init__(self, answers: dict[str, str]):
        self.answers, self.sent = answers, []

    async def command(self, command: str) -> str:
        self.sent.append(command)
        return self.answers.get(command, "")


class FakeBody:
    def __init__(self, results=None):
        self.requests, self.results = [], list(results or [])

    async def request(self, cmd, **params):
        self.requests.append((cmd, params))
        return self.results.pop(0) if self.results else {"ok": True, "message": "done"}


ONLINE = "There are 3 of a max of 20 players online: Steve, BuilderAlex, .CraftySam"
POS = "{} has the following entity data: [{}d, 64.0d, {}d]"
OVERWORLD = '{} has the following entity data: "minecraft:overworld"'


def make(answers=None, body=None):
    rcon = FakeRcon({"list": ONLINE, **(answers or {})})
    names = {"BuilderAlex": "Alex", ".CraftySam": "Sam"}
    box = Toolbox(body or FakeBody(), Game(rcon, "Steve"), Knowledge.load(), call=lambda n: names.get(n, n))
    return box, rcon


def run(box, name, args, asker="BuilderAlex", wants_coords=False):
    return asyncio.run(box.run(name, args, asker, wants_coords))


def test_schemas_enumerate_allowed_values():
    by_name = {t["function"]["name"]: t["function"] for t in tool_schemas(Knowledge.load())}
    assert "village" in by_name["find_structure"]["parameters"]["properties"]["structure"]["enum"]
    assert "diamond" in by_name["item_info"]["parameters"]["properties"]["item"]["enum"]


def test_come_to_checks_player_is_online_before_moving():
    body = FakeBody()
    box, _ = make(body=body)
    assert run(box, "come_to", {"player": "Herobrine"})["ok"] is False
    assert run(box, "come_to", {"player": "@a"})["ok"] is False
    assert body.requests == []
    run(box, "come_to", {"player": "builderalex"})
    assert body.requests == [("come_to", {"username": "BuilderAlex"})]


def test_come_to_teleports_when_player_is_out_of_sight():
    body = FakeBody([{"ok": False, "message": "BuilderAlex is too far away to see"},
                     {"ok": True, "message": "walking to BuilderAlex, 3 blocks away"}])
    box, rcon = make(body=body)
    result = run(box, "come_to", {"player": "BuilderAlex"})
    assert result["ok"] and result["message"].startswith("teleported next to Alex")
    assert "tp Steve BuilderAlex" in rcon.sent


def test_find_structure_gives_distance_direction_and_coords_only_when_asked():
    box, rcon = make({
        "data get entity BuilderAlex Dimension": OVERWORLD.format("BuilderAlex"),
        "data get entity BuilderAlex Pos": POS.format("BuilderAlex", "-106.3", "-691.5"),
        "execute at BuilderAlex run locate structure #minecraft:village":
            "The nearest #minecraft:village (minecraft:village_taiga) is at [-1808, ~, 304] (1971 blocks away)",
    })
    result = run(box, "find_structure", {"structure": "village"})
    assert result == {"ok": True, "message": "nearest village: 1971 blocks south-west of Alex"}
    box._last_locate.clear()
    result = run(box, "find_structure", {"structure": "village"}, wants_coords=True)
    assert result["message"].endswith("They asked for coordinates, so tell them: x -1808, z 304")


def test_find_structure_in_wrong_dimension_explains_instead_of_searching():
    box, rcon = make({"data get entity BuilderAlex Dimension": OVERWORLD.format("BuilderAlex")})
    result = run(box, "find_structure", {"structure": "nether_fortress"})
    assert not result["ok"] and "only found in the Nether" in result["message"]
    assert not any("locate" in c for c in rcon.sent)


def test_locate_is_rate_limited_per_player_and_rejects_unknown_values():
    box, rcon = make({"data get entity BuilderAlex Dimension": OVERWORLD.format("BuilderAlex")})
    run(box, "find_biome", {"biome": "desert"})
    assert "too often" in run(box, "find_biome", {"biome": "desert"})["message"]
    assert run(box, "find_biome", {"biome": "minecraft:desert run stop"}, asker=".CraftySam")["ok"] is False
    assert not any("stop" in c for c in rcon.sent)


def test_where_is_another_player_adds_direction_from_asker():
    box, _ = make({
        "data get entity .CraftySam Pos": POS.format(".CraftySam", "100.0", "0.0"),
        "data get entity .CraftySam Dimension": OVERWORLD.format(".CraftySam"),
        "data get entity BuilderAlex Pos": POS.format("BuilderAlex", "0.0", "0.0"),
        "data get entity BuilderAlex Dimension": OVERWORLD.format("BuilderAlex"),
    })
    result = run(box, "where_is", {"player": ".CraftySam"})
    assert result["message"] == "Sam is in the Overworld at x=100, y=64, z=0, 100 blocks east of Alex"


def test_check_inventory_reports_hand_armour_gear_then_items():
    box, _ = make({
        "data get entity BuilderAlex SelectedItem":
            'BuilderAlex has the following entity data: {components: {"minecraft:damage": 3}, count: 1, id: "minecraft:diamond_sword"}',
        "data get entity BuilderAlex equipment":
            'BuilderAlex has the following entity data: {head: {count: 1, id: "minecraft:iron_helmet"}, offhand: {count: 1, id: "minecraft:shield"}}',
        "data get entity BuilderAlex Inventory":
            'BuilderAlex has the following entity data: [{components: {"minecraft:damage": 3}, count: 1, Slot: 0b, id: "minecraft:diamond_sword"}, '
            '{components: {"minecraft:damage": 9}, count: 1, Slot: 1b, id: "minecraft:iron_axe"}, {count: 1, Slot: 2b, id: "minecraft:iron_pickaxe"}, '
            '{count: 7, Slot: 3b, id: "minecraft:torch"}, {count: 3, Slot: 4b, id: "minecraft:bone"}]',
    })
    assert run(box, "check_inventory", {})["message"] == (
        "Alex is holding diamond sword in their hand; shield in their offhand; wearing iron helmet; "
        "tools and weapons: diamond sword, iron axe, iron pickaxe; other items: 7 torch, 3 bone"
    )


def test_check_inventory_empty():
    box, _ = make({"data get entity BuilderAlex Inventory": "BuilderAlex has the following entity data: []"})
    assert run(box, "check_inventory", {})["message"] == "Alex's hand is empty; nothing else in their inventory"


def test_nearby_mobs_asks_body_and_uses_nicknames():
    body = FakeBody([{"ok": True, "message": "within 24 blocks of BuilderAlex: hostile mobs: 2 zombie"}])
    box, _ = make(body=body)
    assert run(box, "nearby_mobs", {})["message"] == "within 24 blocks of Alex: hostile mobs: 2 zombie"
    assert body.requests == [("nearby", {"username": "BuilderAlex"})]


def test_item_info_and_unknown_tool():
    box, _ = make()
    assert run(box, "item_info", {"item": "diamond"})["message"].startswith("diamond:")
    assert run(box, "give_diamonds", {})["ok"] is False



def test_recover_path_teleports_to_last_target_and_repeats_command():
    body = FakeBody()
    box, rcon = make(body=body)
    assert asyncio.run(box.recover_path())["ok"] is False  # nothing to recover yet
    run(box, "follow", {"player": ".CraftySam"})
    result = asyncio.run(box.recover_path())
    assert result == {"ok": True, "message": "no path, so teleported next to Sam"}
    assert "tp Steve .CraftySam" in rcon.sent
    assert body.requests[-1] == ("follow", {"username": ".CraftySam"})


def test_starting_a_challenge_makes_steve_follow_to_help():
    import random

    from brain.quests import Challenge, QuestBook, QuestMaster, QuestStore
    body = FakeBody()
    rcon = FakeRcon({"list": ONLINE})
    game = Game(rcon, "Steve")
    logs = Challenge("logs", "quick", "collect", "collect 16 logs", goal=16, suffix="_log", tip="Chop.")
    quests = QuestMaster(QuestBook({"logs": logs}, {"quick": [], "long": []}, 3, []), QuestStore(":memory:"), game,
                         rng=random.Random(1))
    box = Toolbox(body, game, Knowledge.load(), quests=quests)
    result = run(box, "start_challenge", {"length": "quick"}, asker=".CraftySam")
    assert result["ok"] and "following" in result["message"]
    assert body.requests == [("follow", {"username": ".CraftySam"})]
    assert box.following() == ".CraftySam"
    run(box, "stay", {})
    assert box.following() is None



STEVE_INV = ('Steve has the following entity data: [{count: 1, Slot: 0b, id: "minecraft:stone_sword"}, '
             '{count: 3, Slot: 1b, id: "minecraft:cobblestone"}, '
             '{components: {"minecraft:damage": 119}, count: 1, Slot: 6b, id: "minecraft:stone_pickaxe"}]')


class ReplacingRcon(FakeRcon):
    """`item replace` succeeds like on the real server."""

    async def command(self, command):
        if command.startswith("item replace"):
            self.sent.append(command)
            return "Replaced 1 slot(s) on BuilderAlex"
        return await super().command(command)


def give_back_box(player_inv):
    import random

    from brain.quests import QuestBook, QuestMaster, QuestStore
    rcon = ReplacingRcon({"list": ONLINE, "data get entity Steve Inventory": STEVE_INV,
                          "data get entity Steve SelectedItemSlot": "Steve has the following entity data: 0",
                          "data get entity BuilderAlex Inventory": player_inv})
    game = Game(rcon, "Steve")
    store = QuestStore(":memory:")
    store.finish(store.start("x", "logs"), "done")  # one challenge done: Steve has earned his stone sword
    quests = QuestMaster(QuestBook({}, {"quick": [], "long": []}, 3, [{"weapon.mainhand": "stone_sword"}]), store, game,
                         rng=random.Random(1))
    return Toolbox(FakeBody(), game, Knowledge.load(), call=lambda n: {"BuilderAlex": "Alex"}.get(n, n), quests=quests,
                   clock=Clock()), rcon


def test_give_back_moves_exact_items_but_steve_keeps_his_sword():
    box, rcon = give_back_box('BuilderAlex has the following entity data: [{count: 1, Slot: 0b, id: "minecraft:dirt"}]')
    result = run(box, "give_back_items", {"player": "BuilderAlex"})
    assert result == {"ok": True, "message": "Steve put these back in Alex's inventory: 3 cobblestone, stone pickaxe"}
    assert "item replace entity BuilderAlex container.2 from entity Steve container.6" in rcon.sent
    assert "item replace entity Steve container.6 with minecraft:air" in rcon.sent
    assert not any("container.0 " in c for c in rcon.sent if "from entity Steve" in c)


def test_auto_return_only_takes_valuables_after_a_grace_period():
    box, rcon = give_back_box("BuilderAlex has the following entity data: []")
    rcon.answers["data get entity Steve Inventory"] = STEVE_INV.replace(', {components', ']#').split('#')[0]
    asyncio.run(box.give_back("BuilderAlex", only_valuable=True))  # first look: just a sword and cobblestone
    rcon.answers["data get entity Steve Inventory"] = STEVE_INV  # then he picks up a pickaxe
    result = asyncio.run(box.give_back("BuilderAlex", only_valuable=True))
    assert result["ok"] is False  # just picked up: it might be a gift
    box._clock.t += 31
    result = asyncio.run(box.give_back("BuilderAlex", only_valuable=True))
    assert result["message"] == "Steve put these back in Alex's inventory: stone pickaxe"


def test_give_back_with_a_full_inventory():
    full = "BuilderAlex has the following entity data: [" + ", ".join(
        f'{{count: 1, Slot: {n}b, id: "minecraft:dirt"}}' for n in range(36)) + "]"
    box, _ = give_back_box(full)
    result = run(box, "give_back_items", {"player": "BuilderAlex"})
    assert result["ok"] is False and "full" in result["message"]


def test_use_door_asks_the_body_with_time_to_walk_over():
    body = FakeBody()
    box, _ = make(body=body)
    assert asyncio.run(box.run("use_door", {"action": "close"}, "BuilderAlex"))["ok"]
    assert body.requests == [("door", {"timeout": 15.0, "action": "close"})]
    assert asyncio.run(box.run("use_door", {"action": "smash"}, "BuilderAlex"))["ok"] is False


def test_time_and_weather_reads_the_sky_where_the_player_is():
    body = FakeBody([{"ok": True, "message": "ok", "time": 15000, "raining": True, "thunder": False}])
    box, rcon = make(body=body)
    rcon.answers["execute at BuilderAlex if biome ~ ~ ~ minecraft:badlands"] = ""
    result = asyncio.run(box.run("time_and_weather", {}, "BuilderAlex"))
    assert result["ok"] and "It's night" in result["message"] and "morning comes in about 7 minutes" in result["message"]
    assert body.requests == [("world", {})]


def test_give_one_item_they_ask_for():
    box, rcon = give_back_box("BuilderAlex has the following entity data: []")
    result = run(box, "give_back_items", {"player": "BuilderAlex", "item": "the pickaxe"})
    assert result == {"ok": True, "message": "Steve put these back in Alex's inventory: stone pickaxe"}
    assert not any("container.6" not in c for c in rcon.sent if "from entity Steve" in c)


def test_asking_for_an_item_steve_doesnt_have_says_what_he_has():
    box, rcon = give_back_box("BuilderAlex has the following entity data: []")
    result = run(box, "give_back_items", {"player": "BuilderAlex", "item": "Wheat"})
    assert result["ok"] is False
    assert "doesn't have any wheat" in result["message"] and "cobblestone" in result["message"]
    assert not any(c.startswith("item replace") for c in rcon.sent)


def test_matching_items_prefers_the_exact_item():
    from brain.game import Slot
    from brain.tools import matching_items
    slots = [Slot(0, "wheat_seeds", 5, False), Slot(1, "wheat", 1, False), Slot(2, "stone_pickaxe", 1, True)]
    assert [s.item for s in matching_items("wheat", slots)] == ["wheat"]
    assert [s.item for s in matching_items("some Wheat Seeds", slots)] == ["wheat_seeds"]
    assert [s.item for s in matching_items("pickaxes", slots)] == ["stone_pickaxe"]
    assert matching_items("bread", slots) == []


def test_teleport_lands_next_to_the_player_facing_them_not_on_top():
    box, rcon = make()
    spot = ("execute at BuilderAlex rotated ~ 0 positioned ^2 ^ ^ positioned ~ ~0 ~ align xz positioned ~0.5 ~ ~0.5")
    rcon.answers[f"{spot} {ROOM_TO_STAND}"] = "Test passed"
    asyncio.run(box._game.teleport_bot_to("BuilderAlex"))
    assert rcon.sent[-1] == f"{spot} run tp Steve ~ ~ ~ facing entity BuilderAlex eyes"
    assert "tp Steve BuilderAlex" not in rcon.sent
    assert "^ ^ ^-2" in rcon.sent[0]  # behind them first


def test_teleport_with_no_room_anywhere_falls_back_to_their_spot():
    box, rcon = make()
    asyncio.run(box._game.teleport_bot_to("BuilderAlex"))
    assert rcon.sent[-1] == "tp Steve BuilderAlex"


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def leash_box(steve_at, dim="overworld"):
    clock = Clock()
    rcon = FakeRcon({"list": ONLINE, "data get entity Steve Pos": POS.format("Steve", steve_at, 0),
                     "data get entity Steve Dimension": f'Steve has the following entity data: "minecraft:{dim}"',
                     "data get entity BuilderAlex Pos": POS.format("BuilderAlex", 0, 0),
                     "data get entity BuilderAlex Dimension": OVERWORLD.format("BuilderAlex")})
    body = FakeBody()
    box = Toolbox(body, Game(rcon, "Steve"), Knowledge.load(), call=lambda n: "Alex", clock=clock)
    run(box, "follow", {"player": "BuilderAlex"})
    return box, body, rcon, clock


def test_leash_waits_a_moment_then_teleports_when_steve_falls_behind():
    box, body, rcon, clock = leash_box(50)
    assert asyncio.run(box.keep_up()) is None
    clock.t += 9
    result = asyncio.run(box.keep_up())
    assert "fell behind Alex" in result["message"]
    assert rcon.sent[-1] == "tp Steve BuilderAlex" and body.requests[-1] == ("follow", {"username": "BuilderAlex"})


def test_leash_teleports_at_once_when_far_or_in_another_dimension():
    for box, *_ in (leash_box(500), leash_box(5, dim="the_nether")):
        assert "fell behind" in asyncio.run(box.keep_up())["message"]


def test_leash_leaves_steve_alone_when_close_or_told_to_stay():
    box, body, _, clock = leash_box(10)
    assert asyncio.run(box.keep_up()) is None
    box, body, _, clock = leash_box(500)
    run(box, "stay", {})
    assert asyncio.run(box.keep_up()) is None


def test_a_gift_is_kept_and_not_handed_back():
    box, rcon = give_back_box("BuilderAlex has the following entity data: []")
    result = run(box, "take_gift", {"item": "pickaxe"})
    assert result["ok"] and result["message"].startswith("Alex just gave you (Steve) a present: stone pickaxe.")
    box._clock.t += 60
    assert asyncio.run(box.give_back("BuilderAlex", only_valuable=True))["ok"] is False
    result = run(box, "give_back_items", {"player": "BuilderAlex"})
    assert result["message"] == "Steve put these back in Alex's inventory: 3 cobblestone"


def test_a_gift_asked_for_by_name_goes_back():
    box, _ = give_back_box("BuilderAlex has the following entity data: []")
    run(box, "take_gift", {"item": "pickaxe"})
    result = run(box, "give_back_items", {"player": "BuilderAlex", "item": "pickaxe"})
    assert result["message"] == "Steve put these back in Alex's inventory: stone pickaxe"
    assert "stone_pickaxe" not in box._bag.mine


def test_a_gift_mentioned_before_it_is_thrown_is_kept_once_picked_up():
    box, rcon = give_back_box("BuilderAlex has the following entity data: []")
    result = run(box, "take_gift", {"item": "diamond sword"})
    assert result["ok"] and "throw it to you" in result["message"]
    rcon.answers["data get entity Steve Inventory"] = STEVE_INV.replace("stone_pickaxe", "diamond_sword")
    box._clock.t += 40
    assert asyncio.run(box.give_back("BuilderAlex", only_valuable=True))["ok"] is False
    assert "diamond_sword" in box._bag.mine


def test_steve_keeps_his_earned_sword_even_when_asked():
    box, _ = give_back_box("BuilderAlex has the following entity data: []")
    result = run(box, "give_back_items", {"player": "BuilderAlex", "item": "sword"})
    assert result["ok"] is False and "Steve's own" in result["message"]


def test_keep_this_keeps_what_steve_just_picked_up():
    box, rcon = give_back_box("BuilderAlex has the following entity data: []")
    rcon.answers["data get entity Steve Inventory"] = STEVE_INV.replace(', {components', ']#').split('#')[0]
    asyncio.run(box.give_back("BuilderAlex", only_valuable=True))
    rcon.answers["data get entity Steve Inventory"] = STEVE_INV.replace("stone_pickaxe", "iron_axe")
    box._clock.t += 5
    result = run(box, "take_gift", {"item": "this"})
    assert result["message"].startswith("Alex just gave you (Steve) a present: iron axe.")
    assert "fight with your best weapon" in result["message"]


def test_steve_lists_his_own_things_and_what_he_picked_up():
    box, _ = give_back_box("BuilderAlex has the following entity data: []")
    box._bag.keep(["stone_pickaxe"])
    message = run(box, "steve_inventory", {})["message"]
    assert "his own things: stone pickaxe, stone sword" in message and "picked up (they go back" in message
    assert "3 cobblestone" in message


def test_how_to_craft_uses_the_recipe_book_then_the_notes():
    from brain.recipes import Recipe, Recipes
    box = Toolbox(FakeBody(), Game(FakeRcon({}), "Steve"), Knowledge.load(),
                  recipes=Recipes([Recipe("minecraft:crafting_shaped", "minecraft:bread", 1, "Bread: 3 wheat in a row.")]))
    assert run(box, "how_to_craft", {"item": "bread"})["message"] == "recipe from the game itself: Bread: 3 wheat in a row."
    assert run(box, "how_to_craft", {"item": "diamonds"})["message"].startswith("no crafting recipe, but: diamond:")
    assert run(box, "how_to_craft", {"item": "unicorn"})["ok"] is False


def test_look_it_up_prefers_steves_notes_then_the_wiki():
    class FakeWiki:
        async def look_up(self, topic):
            return ("Sniffer", "A sniffer digs up seeds.") if topic == "sniffer" else None

    box = Toolbox(FakeBody(), Game(FakeRcon({}), "Steve"), Knowledge.load(), wiki=FakeWiki())
    assert run(box, "look_it_up", {"topic": "diamonds"})["message"].startswith("from Steve's notebook: diamond:")
    assert run(box, "look_it_up", {"topic": "sniffer"})["message"] == (
        "from the Minecraft Wiki page 'Sniffer': A sniffer digs up seeds.")
    assert run(box, "look_it_up", {"topic": "unicorn"})["ok"] is False


def test_help_me_fight_sends_him_to_defend_the_speaker_and_he_keeps_up_with_them():
    body = FakeBody()
    box, _ = make(body=body)
    assert run(box, "defend", {}, asker=".CraftySam")["ok"]
    assert body.requests[-1] == ("defend", {"username": ".CraftySam"})
    assert box.following() == ".CraftySam"  # the leash keeps him with them
