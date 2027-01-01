import asyncio
import random

import pytest

from brain.game import Game, parse_score
from brain.quests import Challenge, QuestBook, QuestMaster, QuestStore, _validate

ONLINE = "There are 2 of a max of 20 players online: Steve, .CraftySam"
SAM = ".CraftySam"
INV = '.CraftySam has the following entity data: [{count: 10, Slot: 0b, id: "minecraft:oak_log"}, {count: 4, Slot: 1b, id: "minecraft:birch_log"}]'
NO_EQUIP = ".CraftySam has the following entity data: {}"
OVERWORLD = '.CraftySam has the following entity data: "minecraft:overworld"'
POS = ".CraftySam has the following entity data: [{}d, 64.0d, {}d]"


class FakeRcon:
    def __init__(self, answers):
        self.answers, self.sent = dict(answers), []

    async def command(self, command):
        self.sent.append(command)
        if "type=minecraft:villager" in command:
            return "Test passed. Count: 6"
        if command.endswith("forceload query"):
            return "No force loaded chunks were found in minecraft:overworld"
        return self.answers.get(command, "")


LOGS = Challenge("logs", "quick", "collect", "collect 16 logs", goal=16, suffix="_log", tip="Chop trees.")
SHIELD = Challenge("shield", "quick", "collect", "craft a shield", items=("shield",), tip="Iron and planks.")
ZOMBIES = Challenge("zombies", "quick", "defeat", "defeat 5 zombies", goal=5, mob="zombie", tip="At night.")
VILLAGE = Challenge("village", "long", "structure", "visit a village", target="village", tip="Plains.")
GEAR = [{"weapon.mainhand": "stone_sword"}, {"weapon.mainhand": "iron_sword"}]


def make(challenges, answers=None, daily=3):
    book = QuestBook({c.key: c for c in challenges},
                     {"quick": [("bread", 6)], "long": [("diamond", 1)]}, daily, GEAR)
    rcon = FakeRcon({"list": ONLINE, f"data get entity {SAM} Inventory": INV,
                     f"data get entity {SAM} equipment": NO_EQUIP,
                     f"data get entity {SAM} Dimension": OVERWORLD,
                     f"give {SAM} minecraft:bread 6": f"Gave 6 [Bread] to {SAM}", **(answers or {})})
    store = QuestStore(":memory:")
    master = QuestMaster(book, store, Game(rcon, "Steve"), call=lambda n: "Sam" if n == SAM else n,
                         rng=random.Random(1))
    return master, store, rcon


def run(coro):
    return asyncio.run(coro)


def test_real_quest_file_loads():
    book = QuestBook.load()
    assert {c.size for c in book.challenges.values()} == {"quick", "long"}
    assert len(book.steve_gear) == 3


def test_validation_rejects_unknown_ids():
    with pytest.raises(ValueError):
        _validate(Challenge("x", "quick", "collect", "t", items=("diamond; op Sam",)))
    with pytest.raises(ValueError):
        _validate(Challenge("x", "long", "structure", "t", target="secret_base"))


def test_parse_score():
    assert parse_score("Sam has 3 [q_kill_zombie]") == 3
    assert parse_score("Can't get value of q_kill_zombie for Sam; none is set") is None


def test_collect_counts_inventory_and_completes_with_reward_and_gear():
    master, store, rcon = make([LOGS])
    started = run(master.start(SAM, "quick"))
    assert started["ok"] and "collect 16 logs" in started["message"] and "small surprise" in started["message"]
    assert started["say"] == "New quest for Sam: collect 16 logs! Tip: Chop trees."
    progress = run(master.check(SAM))
    assert "progress 14 of 16" in progress["message"]
    assert progress["say"] == "Sam's quest: collect 16 logs. Progress 14 of 16."
    rcon.answers[f"data get entity {SAM} Inventory"] = INV.replace("count: 4", "count: 6")
    done = run(master.check(SAM))["message"]
    assert "Sam completed" in done and "6 bread" in done and "stone sword" in done
    assert f"give {SAM} minecraft:bread 6" in rcon.sent
    assert "give Steve minecraft:stone_sword" in rcon.sent  # into his inventory, not over what he holds
    assert not any("weapon.mainhand" in c for c in rcon.sent)
    assert store.active(SAM) is None


def test_collect_challenges_they_already_finished_are_skipped():
    master, _, _ = make([LOGS], {f"data get entity {SAM} Inventory": INV.replace("count: 10", "count: 20")})
    assert run(master.start(SAM, "quick"))["ok"] is False


def test_one_challenge_at_a_time_and_give_up():
    master, store, _ = make([LOGS, SHIELD])
    run(master.start(SAM, "quick"))
    again = run(master.start(SAM, "quick"))
    assert again["ok"] is False and "already has a challenge" in again["message"]
    assert run(master.give_up(SAM))["ok"]
    assert store.active(SAM) is None
    assert run(master.give_up(SAM))["ok"] is False


def test_offhand_shield_counts():
    master, _, rcon = make([SHIELD])
    run(master.start(SAM, "quick"))
    rcon.answers[f"data get entity {SAM} equipment"] = (
        f'{SAM} has the following entity data: {{offhand: {{count: 1, id: "minecraft:shield"}}}}')
    assert "completed" in run(master.check(SAM))["message"]


def test_defeat_counts_from_the_start_of_the_challenge():
    get = f"scoreboard players get {SAM} q_kill_zombie"
    master, _, rcon = make([ZOMBIES], {get: f"{SAM} has 7 [q_kill_zombie]"})
    run(master.start(SAM, "quick"))
    rcon.answers[get] = f"{SAM} has 9 [q_kill_zombie]"
    assert "progress 2 of 5" in run(master.check(SAM))["message"]
    rcon.answers[get] = f"{SAM} has 12 [q_kill_zombie]"
    assert "completed" in run(master.check(SAM))["message"]


def test_structure_challenge_gives_direction_and_completes_on_arrival():
    locate = f"execute at {SAM} run locate structure #minecraft:village"
    master, _, rcon = make([VILLAGE], {
        f"data get entity {SAM} Pos": POS.format("0.0", "0.0"),
        locate: "The nearest #minecraft:village (minecraft:village_plains) is at [500, ~, 0] (500 blocks away)",
    })
    started = run(master.start(SAM, "long"))
    assert "500 blocks east of Sam" in started["message"] and "big surprise" in started["message"]
    assert "500 blocks east" in run(master.check(SAM))["message"]
    rcon.answers[f"data get entity {SAM} Pos"] = POS.format("480.0", "10.0")
    rcon.answers[f"give {SAM} minecraft:diamond 1"] = f"Gave 1 [Diamond] to {SAM}"
    assert "1 diamond" in run(master.check(SAM))["message"]


def test_far_structures_are_skipped():
    master, _, _ = make([VILLAGE], {
        f"data get entity {SAM} Pos": POS.format("0.0", "0.0"),
        f"execute at {SAM} run locate structure #minecraft:village":
            "The nearest #minecraft:village (minecraft:village_plains) is at [5000, ~, 0] (5000 blocks away)",
    })
    assert run(master.start(SAM, "long"))["ok"] is False


def test_daily_reward_cap():
    master, _, rcon = make([LOGS, SHIELD], daily=1)
    rcon.answers[f"data get entity {SAM} Inventory"] = "[]"
    run(master.start(SAM, "quick"))
    rcon.answers[f"data get entity {SAM} Inventory"] = INV.replace("count: 4", "count: 6") + \
        ' {count: 1, Slot: 2b, id: "minecraft:shield"}'
    assert "6 bread" in run(master.check(SAM))["message"]
    rcon.answers[f"data get entity {SAM} Inventory"] = "[]"
    assert "used up" in run(master.start(SAM, "quick"))["message"]
    rcon.answers[f"data get entity {SAM} Inventory"] = INV.replace("count: 4", "count: 6") + \
        ' {count: 1, Slot: 2b, id: "minecraft:shield"}'
    done = run(master.check(SAM))["message"]
    assert "No reward this time" in done and "iron sword" in done


def test_poll_only_checks_online_players():
    master, _, rcon = make([LOGS])
    run(master.start(SAM, "quick"))
    rcon.answers[f"data get entity {SAM} Inventory"] = INV.replace("count: 4", "count: 6")
    assert run(master.poll(set())) == []
    done = run(master.poll({SAM}))
    assert [(e.player, e.kind) for e in done] == [(SAM, "done")]
    assert done[0].say == "Quest complete, Sam: collect 16 logs! Reward: 6 bread."


def test_poll_cheers_when_the_count_goes_up():
    get = f"scoreboard players get {SAM} q_kill_zombie"
    master, _, rcon = make([ZOMBIES], {get: f"{SAM} has 1 [q_kill_zombie]"})
    run(master.start(SAM, "quick"))
    assert run(master.poll({SAM})) == []  # first look just records 0 of 5
    rcon.answers[get] = f"{SAM} has 3 [q_kill_zombie]"
    events = run(master.poll({SAM}))
    assert [e.kind for e in events] == ["progress"] and "2 of 5" in events[0].message
    assert run(master.poll({SAM})) == []  # no change, no cheer


def test_poll_cheers_trip_milestones():
    pos = f"data get entity {SAM} Pos"
    master, _, rcon = make([VILLAGE], {
        pos: POS.format("0.0", "0.0"),
        f"execute at {SAM} run locate structure #minecraft:village":
            "The nearest #minecraft:village (minecraft:village_plains) is at [1200, ~, 0] (1200 blocks away)",
    })
    run(master.start(SAM, "long"))
    assert run(master.poll({SAM})) == []
    rcon.answers[pos] = POS.format("300.0", "0.0")  # 900 to go: under 1000
    events = run(master.poll({SAM}))
    assert len(events) == 1 and "900 blocks east" in events[0].message
    rcon.answers[pos] = POS.format("350.0", "0.0")
    assert run(master.poll({SAM})) == []


def test_look_for_loads_from_yaml():
    book = QuestBook.load()
    assert "coal_ore" in book.challenges["coal"].look_blocks
    assert book.challenges["zombies"].look_mobs == ("zombie",)


def test_structure_challenge_switches_to_a_closer_one():
    locate = f"execute at {SAM} run locate structure #minecraft:village"
    master, _, rcon = make([VILLAGE], {
        f"data get entity {SAM} Pos": POS.format("0.0", "0.0"),
        locate: "The nearest #minecraft:village (minecraft:village_plains) is at [500, ~, 0] (500 blocks away)",
    })
    run(master.start(SAM, "long"))
    rcon.answers[locate] = "The nearest #minecraft:village (minecraft:village_taiga) is at [0, ~, 100] (100 blocks away)"
    (event,) = run(master.poll({SAM}))
    assert event.kind == "detour"
    assert event.say == "There's a closer village now, so head there instead: it's about 100 blocks south of Sam."
    assert "The village is about 100 blocks south" in run(master.check(SAM))["message"]  # only news once
