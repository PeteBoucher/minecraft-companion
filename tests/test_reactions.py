import asyncio

from brain.game import Found
from brain.reactions import GAP_S, HEALTH_GAP_S, STALE_S, Reactions

SAM = ".CraftySam"


class FakeGame:
    def __init__(self):
        self.health_of = {SAM: 20.0}
        self.pos_of = {SAM: (0.0, 64.0, 0.0)}
        self.dim_of = {SAM: "overworld"}
        self.biome_of = {SAM: "plains"}
        self.structures: dict[str, Found] = {}
        self.located: list[str] = []
        self.death = ("overworld", 0, 64, -100)
        self.keep = False
        self.steve = ("overworld", (5.0, 64.0, 0.0))
        self.bot_name = "Steve"
        self.inventory_of: dict[str, dict[str, int]] = {}

    async def bot_where(self):
        return self.steve

    async def health(self, p):
        return self.health_of.get(p)

    async def position(self, p):
        return self.pos_of.get(p)

    async def dimension(self, p):
        return self.dim_of.get(p)

    async def biome(self, p, guess=None):
        return self.biome_of.get(p)

    async def locate_structure(self, p, s):
        self.located.append(s)
        return self.structures.get(s)

    async def last_death(self, p):
        return self.death

    async def keep_inventory(self):
        return self.keep

    async def inventory(self, p):
        return self.inventory_of.get(p, {})


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(spoke=float("-inf")):
    game, clock = FakeGame(), Clock()
    reactions = Reactions(game, call=lambda n: "Sam" if n == SAM else n, clock=clock,
                          last_spoke=lambda: spoke, seen_file=None, sleep=lambda s: asyncio.sleep(0))
    return reactions, game, clock


def run(coro):
    return asyncio.run(coro)


def facts(reactions):
    return [r.fact for r in reactions]


def test_first_look_is_a_baseline():
    reactions, _, _ = make()
    assert run(reactions.tick({SAM})) == []


def test_advancement_is_celebrated():
    reactions, _, _ = make()
    reactions.on_body({"type": "advancement", "username": SAM, "title": "Stone Age", "kind": "task"})
    assert facts(run(reactions.tick({SAM}))) == ['Sam just earned the advancement "Stone Age"']


def test_one_reaction_at_a_time_with_a_gap():
    reactions, _, clock = make()
    for title in ("Stone Age", "Getting an Upgrade"):
        reactions.on_body({"type": "advancement", "username": SAM, "title": title, "kind": "task"})
    assert len(run(reactions.tick({SAM}))) == 1
    clock.now += 5
    assert run(reactions.tick({SAM})) == []
    clock.now += GAP_S
    assert "Getting an Upgrade" in facts(run(reactions.tick({SAM})))[0]


def test_stale_reactions_are_dropped():
    reactions, _, clock = make()
    for title in ("Stone Age", "Getting an Upgrade"):
        reactions.on_body({"type": "advancement", "username": SAM, "title": title, "kind": "task"})
    run(reactions.tick({SAM}))
    clock.now += STALE_S + 1
    assert run(reactions.tick({SAM})) == []


def test_waits_while_steve_is_talking():
    reactions, _, clock = make(spoke=1000.0)
    reactions.on_body({"type": "advancement", "username": SAM, "title": "Stone Age", "kind": "task"})
    assert run(reactions.tick({SAM})) == []


def test_low_health_warns_once_until_healed():
    reactions, game, clock = make()
    game.health_of[SAM] = 5.0
    got = run(reactions.tick({SAM}))
    assert facts(got) == ["Sam is low on health, only 2 hearts left"]
    clock.now += HEALTH_GAP_S + 1
    assert run(reactions.tick({SAM})) == []  # still low: no nagging
    game.health_of[SAM] = 20.0
    run(reactions.tick({SAM}))
    game.health_of[SAM] = 4.0
    clock.now += HEALTH_GAP_S + 1
    assert "low on health" in facts(run(reactions.tick({SAM})))[0]


def test_low_health_warning_is_canned_and_skips_the_lookout():
    reactions, game, clock = make()
    game.health_of[SAM] = 5.0
    [got] = run(reactions.tick({SAM}))
    assert got.canned and "Sam" in got.say and "2 hearts" in got.say
    assert game.located == []  # no slow structure lookups before the warning goes out
    one = run(reactions.tick({SAM}))  # no warning pending: the lookout runs again
    assert one == [] and len(game.located) == 1


def test_urgent_goes_straight_away():
    reactions, game, clock = make(spoke=1000.0)
    game.health_of[SAM] = 3.0
    assert "low on health" in facts(run(reactions.tick({SAM})))[0]


def test_new_biome_but_not_rivers_and_not_twice():
    reactions, game, clock = make()
    run(reactions.tick({SAM}))
    game.biome_of[SAM] = "river"
    clock.now += 200
    assert run(reactions.tick({SAM})) == []
    game.biome_of[SAM] = "cherry_grove"
    clock.now += 200
    assert facts(run(reactions.tick({SAM}))) == ["Sam just walked into a cherry grove biome"]
    game.biome_of[SAM] = "plains"
    clock.now += 200
    assert run(reactions.tick({SAM})) == []  # where they started: not news
    game.biome_of[SAM] = "cherry_grove"
    clock.now += 200
    assert run(reactions.tick({SAM})) == []  # named a few minutes ago


def test_snow_or_rain_depends_on_the_biome():
    reactions, game, clock = make()
    game.biome_of[SAM] = "snowy_plains"
    run(reactions.tick({SAM}))
    reactions.on_body({"type": "weather", "raining": True, "thunder": False})
    assert facts(run(reactions.tick({SAM}))) == ["It just started snowing where Sam is"]


def test_no_rain_talk_in_the_desert():
    reactions, game, clock = make()
    game.biome_of[SAM] = "desert"
    run(reactions.tick({SAM}))
    reactions.on_body({"type": "weather", "raining": True, "thunder": False})
    assert run(reactions.tick({SAM})) == []


def test_thunder_and_dusk_warnings():
    reactions, _, clock = make()
    run(reactions.tick({SAM}))
    reactions.on_body({"type": "weather", "raining": True, "thunder": True})
    assert facts(run(reactions.tick({SAM}))) == ["A thunderstorm just started"]
    reactions.on_body({"type": "dusk", "dimension": "minecraft:overworld"})
    clock.now += GAP_S
    assert "sun is setting" in facts(run(reactions.tick({SAM})))[0]


def test_no_dusk_warning_in_the_nether():
    reactions, game, _ = make()
    game.dim_of[SAM] = "the_nether"
    run(reactions.tick({SAM}))
    reactions.on_body({"type": "dusk", "dimension": "overworld"})
    assert run(reactions.tick({SAM})) == []


def test_structure_nearby_is_pointed_out_once():
    reactions, game, clock = make()
    game.structures["village"] = Found(60, 0, 60)
    got = []
    for _ in range(12):  # one locate per tick
        got += run(reactions.tick({SAM}))
        clock.now += GAP_S
    assert facts(got) == ["There's a village about 60 blocks east of Sam"]
    game.pos_of[SAM] = (100.0, 64.0, 0.0)  # moved: everything is checked again, but the village is known
    for _ in range(12):
        assert run(reactions.tick({SAM})) == []
        clock.now += GAP_S


def test_a_village_the_trip_passed_over_is_not_pointed_out():
    asked = []

    def passed_over(players, structure, x, z):
        asked.append((players, structure, x, z))
        return quiet
    game, clock = FakeGame(), Clock()
    reactions = Reactions(game, clock=clock, seen_file=None, passed_over=passed_over)
    game.structures["village"] = Found(60, 0, 60)
    quiet, got = True, []
    for _ in range(12):
        got += run(reactions.tick({SAM}))
        clock.now += GAP_S
    assert got == [] and asked == [([SAM], "village", 60, 0)]
    quiet = False  # the trip is over, and they come by again
    game.pos_of[SAM] = (0.0, 64.0, 30.0)
    for _ in range(12):
        got += run(reactions.tick({SAM}))
        clock.now += GAP_S
    assert len(got) == 1 and "village" in got[0].fact


def test_structures_are_not_rechecked_until_the_player_moves():
    reactions, game, _ = make()
    for _ in range(15):
        run(reactions.tick({SAM}))
    assert len(game.located) == 11  # each overworld lookout once


def test_home_village_is_not_news():
    reactions, game, _ = make()
    game.structures["village"] = Found(5, 5, 7)
    got = []
    for _ in range(12):
        got += run(reactions.tick({SAM}))
    assert got == []


def test_dangerous_structures_come_with_a_warning():
    reactions, game, clock = make()
    game.structures["pillager_outpost"] = Found(0, -80, 80)
    got = []
    for _ in range(12):
        got += run(reactions.tick({SAM}))
        clock.now += GAP_S
    assert "pillagers" in got[0].how and "north" in got[0].fact


def test_death_comforts_and_points_to_their_things():
    async def scenario():
        reactions, game, _ = make()
        game.health_of[SAM] = 0.0
        reactions.on_body({"type": "death", "username": SAM, "text": f"{SAM} was slain by Zombie"})
        await asyncio.sleep(0)
        game.health_of[SAM] = 20.0  # respawned at 0, 64, 0; died 100 blocks north
        for _ in range(5):
            await asyncio.sleep(0)
        return await reactions.tick({SAM})
    got = run(scenario())
    assert got[0].fact == "Sam just died (Sam was slain by Zombie)"
    assert got[0].say == "Sam, your things are about 100 blocks north of you. Hurry, dropped items vanish after 5 minutes!"


def test_death_with_keep_inventory_only_comforts():
    async def scenario():
        reactions, game, _ = make()
        game.keep = True
        reactions.on_body({"type": "death", "username": SAM, "text": f"{SAM} fell from a high place"})
        for _ in range(5):
            await asyncio.sleep(0)
        return await reactions.tick({SAM})
    got = run(scenario())
    assert "fell from a high place" in got[0].fact and got[0].say == ""


def far_away(game):
    game.steve = ("overworld", (500.0, 64.0, 0.0))


def test_no_scenery_talk_when_steve_is_far_away():
    reactions, game, clock = make()
    far_away(game)
    game.structures["village"] = Found(60, 0, 60)
    run(reactions.tick({SAM}))
    game.biome_of[SAM] = "cherry_grove"
    reactions.on_body({"type": "weather", "raining": True, "thunder": True})
    reactions.on_body({"type": "dusk", "dimension": "overworld"})
    got = []
    for _ in range(12):
        clock.now += GAP_S
        got += run(reactions.tick({SAM}))
    assert got == [] and game.located == []


def test_steve_in_another_dimension_is_not_near():
    reactions, game, clock = make()
    game.steve = ("the_nether", (0.0, 64.0, 0.0))
    run(reactions.tick({SAM}))
    game.biome_of[SAM] = "cherry_grove"
    clock.now += 200
    assert run(reactions.tick({SAM})) == []


def test_personal_news_reaches_players_anywhere():
    reactions, game, clock = make()
    far_away(game)
    reactions.on_body({"type": "advancement", "username": SAM, "title": "Stone Age", "kind": "task"})
    assert len(run(reactions.tick({SAM}))) == 1
    game.health_of[SAM] = 4.0
    assert "low on health" in facts(run(reactions.tick({SAM})))[0]


def test_walking_back_to_steve_is_not_a_new_biome():
    reactions, game, clock = make()
    far_away(game)
    run(reactions.tick({SAM}))
    game.biome_of[SAM] = "cherry_grove"  # changed while away from Steve: baseline moves silently
    clock.now += 200
    run(reactions.tick({SAM}))
    game.steve = ("overworld", (5.0, 64.0, 0.0))
    clock.now += 200
    assert run(reactions.tick({SAM})) == []


def test_steve_jokes_about_his_own_defeat_instead_of_comforting_himself():
    reactions, _, _ = make()
    reactions.on_body({"type": "death", "username": "Steve", "text": "Steve was shot by Skeleton"})
    got = run(reactions.tick({SAM}))
    assert got[0].fact.startswith("You (Steve) just died: Steve was shot by Skeleton. You respawned at your bed")
    assert "what got you" in got[0].how and got[0].say == ""


def test_steve_dying_drops_his_badly_hurt_line():
    # Overnight: "badly hurt", dead seconds later, then a nonsense line about being hurt.
    reactions, _, clock = make()
    reactions.on_body({"type": "hurt", "health": 8})
    reactions.on_body({"type": "death", "username": "Steve", "text": "Steve was slain by Phantom"})
    got = run(reactions.tick({SAM}))
    assert facts(got) == ["You (Steve) just died: Steve was slain by Phantom. You respawned at your bed (or the world "
                          "spawn if you have none); you'll be back with the players soon"]
    clock.now += 100
    assert run(reactions.tick({SAM})) == []


def test_steve_says_when_he_backs_off_hurt():
    reactions, _, _ = make()
    reactions.on_body({"type": "hurt", "health": 7})
    got = run(reactions.tick({SAM}))
    assert "badly hurt (7 of 20 health)" in got[0].fact


def test_thunder_without_rain_is_not_a_storm():
    reactions, _, _ = make()
    reactions.on_body({"type": "weather", "raining": False, "thunder": True})
    assert run(reactions.tick({SAM})) == []


def dig(reactions, what, block="suspicious_gravel"):
    async def scenario():
        reactions.on_body({"type": "dig_site", "what": what, "username": SAM, "block": block})
        for _ in range(3):
            await asyncio.sleep(0)
        return await reactions.tick({SAM})
    return run(scenario())


def test_breaking_suspicious_gravel_gets_a_brush_tip_with_the_recipe():
    reactions, _, _ = make()
    got = dig(reactions, "broke")
    assert "Sam just broke suspicious gravel" in got[0].fact and "1 feather, 1 copper ingot and 1 stick" in got[0].how


def test_a_player_with_a_brush_is_told_to_use_it():
    reactions, game, _ = make()
    game.inventory_of[SAM] = {"brush": 1}
    got = dig(reactions, "spotted", "suspicious_sand")
    assert "suspicious sand right by Sam" in got[0].fact and "They have a brush" in got[0].how


def test_brush_tips_are_not_repeated():
    reactions, _, clock = make()
    assert dig(reactions, "broke")
    clock.now += 60
    assert dig(reactions, "broke") == [] and dig(reactions, "spotted") == []
    clock.now += 200
    assert dig(reactions, "spotted")
    clock.now += 60
    assert dig(reactions, "spotted") == []


def test_advancements_come_with_a_celebration_hop():
    reactions, _, _ = make()
    reactions.on_body({"type": "advancement", "username": SAM, "title": "[Stone Age]", "kind": "task"})
    assert run(reactions.tick({SAM}))[0].gesture == "celebrate"


def test_a_filled_crater_gets_a_word_and_a_missing_dirt_one_says_what_it_needs():
    reactions, _, _ = make()
    reactions.on_body({"type": "crater", "reason": "done", "placed": 14, "left": 0, "username": SAM})
    [said] = run(reactions.tick({SAM}))
    assert "filled it with 14 dirt" in said.fact
    reactions, _, _ = make()
    reactions.on_body({"type": "crater", "reason": "no_dirt", "placed": 0, "left": 14, "username": SAM})
    [said] = run(reactions.tick({SAM}))
    assert "need 14 more dirt" in said.fact
    reactions, _, _ = make()
    reactions.on_body({"type": "crater", "reason": "nothing_to_fill", "placed": 0, "left": 0, "username": SAM})
    assert run(reactions.tick({SAM})) == []


def test_all_clear_after_a_fight_and_says_if_some_were_out_of_reach():
    reactions, _, _ = make()
    reactions.on_body({"type": "all_clear", "username": SAM, "left": 0})
    [said] = run(reactions.tick({SAM}))
    assert "all clear" in said.fact and "reach" not in said.fact
    reactions, _, _ = make()
    reactions.on_body({"type": "all_clear", "username": SAM, "left": 2})
    [said] = run(reactions.tick({SAM}))
    assert "2 more are out of his reach" in said.fact
