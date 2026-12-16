import asyncio
from dataclasses import replace

from brain.builds import PLAN_KEEPS_S, BuildStore, Builds, answer, asked_way, bridge_shape, carry_on_answer, material
from brain.game import Game, parse_slots


class FakeRcon:
    def __init__(self, answers: dict[str, str]):
        self.answers, self.sent, self.passes = answers, [], []  # passes: "execute ..." prefixes whose test passes

    async def command(self, command: str) -> str:
        self.sent.append(command)
        if any(command.startswith(p) and " if " in command for p in self.passes):
            return "Test passed"
        return self.answers.get(command, "")


class FakeBody:
    def __init__(self, results=None):
        self.requests, self.results = [], results or {}

    async def request(self, cmd, timeout=5.0, **params):
        self.requests.append((cmd, params))
        return self.results.get(cmd, {"ok": True, "message": "done"})


ONLINE = "There are 2 of a max of 20 players online: Steve, BuilderAlex"
COBBLE = 'Steve has the following entity data: [{count: 20, Slot: 0b, id: "minecraft:cobblestone"}]'
PLANNED = {"ok": True, "way": "east", "blocked": 2, "message": "a wall", "cells": [[1, 65, 0], [1, 66, 0], [2, 65, 0]]}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(inventory=COBBLE, results=None, gatherable=("cobblestone",), chest=None):
    """`chest`: the storage chest's contents (SNBT), at 5 64 5; None: no storage chest."""
    body = FakeBody({"plan_build": PLANNED, **(results or {})})
    clock = Clock()
    answers = {"list": ONLINE, "data get entity Steve Inventory": inventory}
    if chest is not None:
        answers["data get block 5 64 5 Items"] = f"5, 64, 5 has the following block data: {chest}"
    builds = Builds(BuildStore(":memory:"), body, Game(FakeRcon(answers), "Steve"),
                    call=lambda n: {"BuilderAlex": "Alex"}.get(n, n), can_gather=lambda item: item in gatherable, clock=clock,
                    storage=(lambda: (5, 64, 5)) if chest is not None else (lambda: None))
    moves = []

    async def come_to(player):
        moves.append(player)
        return {"ok": True, "message": "walking"}

    builds.connect(come_to)
    builds.settle_s = 0
    original = body.request

    async def request(cmd, timeout=5.0, **params):  # the server's inventory follows what he takes
        result = await original(cmd, timeout, **params)
        if cmd == "withdraw" and result.get("took"):
            took(builds, params["item"], result["took"])
        return result

    body.request = request
    return builds, body, clock, moves


def took(builds, item, n):
    """Steve's server-side inventory gains n of item (in slot 0)."""
    key = "data get entity Steve Inventory"
    have = sum(s.count for s in parse_slots(builds._game._rcon.answers[key]) if s.item == item)
    builds._game._rcon.answers[key] = (f'Steve has the following entity data: [{{count: {have + n}, Slot: 0b, '
                                       f'id: "minecraft:{item}"}}]')


def run(coro):
    return asyncio.run(coro)


def test_materials_in_players_words():
    assert material("cobble", {}) == "cobblestone"
    assert material("Stone Bricks", {}) == "stone_bricks"
    assert material("oak planks", {}) == "oak_planks"
    assert material("birch wood", {}) == "birch_planks"
    assert material("wood", {"spruce_planks": 30, "oak_planks": 4}) == "spruce_planks", "the planks he has most of"
    assert material("brick blocks", {}) == "bricks"
    assert material("diamond blocks", {}) is None
    assert material("tnt", {}) is None


def test_plain_yes_and_no():
    assert answer("yes please") == "confirm_build"
    assert answer("go ahead steve") == "confirm_build"
    assert answer("no thanks") == "cancel_build"
    assert answer("go away") is None
    assert answer("yes but not there") is None
    assert answer("how long will it take?") is None
    assert answer("finish it now") == "confirm_build"


def test_get_the_blocks_first():
    assert answer("gather the material you need first") == "gather_for_build"
    assert answer("ok, get more cobblestone first") == "gather_for_build"
    assert answer("yes, but get the blocks first") == "gather_for_build"


def test_a_wall_is_described_first_and_nothing_is_built():
    builds, body, *_ = make()
    result = run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    assert result["ok"]
    assert "cobblestone wall 2 long and 2 high running east from Alex: 3 blocks" in result["message"]
    assert "2 places already have something in them" in result["message"]
    assert "He has 20 cobblestone" in result["message"]
    assert "until they say yes" in result["message"]
    assert [cmd for cmd, _ in body.requests] == ["plan_build"]
    assert body.requests[0][1] == {"shape": "wall", "username": "BuilderAlex", "length": 2, "height": 2}
    assert builds.waiting_for_yes("BuilderAlex")


def test_sizes_are_kept_within_reach():
    builds, body, *_ = make()
    run(builds.plan("BuilderAlex", "wall", 500, 30, "cobble"))
    assert body.requests[0][1]["length"] == 32 and body.requests[0][1]["height"] == 8


def test_short_of_blocks_he_offers_to_gather_them():
    many = {**PLANNED, "cells": [[i, 65, 0] for i in range(25)]}
    builds, *_ = make(results={"plan_build": many})
    planned = run(builds.plan("BuilderAlex", "wall", 25, 1, "cobblestone"))
    assert "he's 5 short" in planned["message"] and "don't ask it yourself" in planned["message"]
    assert planned["say"] == ("That's 25 cobblestone. I have 20. Shall I gather 5 more and then build it? "
                              "(Or say 'build what you have' for 20 blocks now.)")
    builds, *_ = make(results={"plan_build": many}, inventory='Steve has the following entity data: []')
    planned = run(builds.plan("BuilderAlex", "wall", 25, 1, "glass"))
    assert planned["say"] == "That's 25 glass. I have none. Shall I build it once you give me some?"


NO_COBBLE = 'Steve has the following entity data: [{count: 1, Slot: 0b, id: "minecraft:cobblestone"}]'
MANY = {**PLANNED, "cells": [[i, 65, 0] for i in range(20)]}


def test_short_of_blocks_a_yes_means_gather_them_then_build():
    builds, body, clock, _ = make(inventory=NO_COBBLE, results={"plan_build": MANY})
    planned = run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    assert "Shall I gather 19 more and then build it?" in planned["say"]
    result = run(builds.confirm("BuilderAlex"))
    assert result["gather"] == ("cobblestone", 19) and "build" not in [c for c, _ in body.requests]


def test_a_build_waiting_for_blocks_carries_on_when_he_has_some():
    builds, body, clock, _ = make(inventory='Steve has the following entity data: []', results={"plan_build": MANY},
                                  gatherable=())
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    assert "waits" in run(builds.confirm("BuilderAlex"))["message"]
    assert run(builds.tick()) == []  # still none
    builds._game._rcon.answers["data get entity Steve Inventory"] = COBBLE  # dropped at his feet, "for the wall"
    assert run(builds.tick()) == [] and builds.busy  # carries on without a word: the end of it is announced
    assert body.requests[-1][0] == "build" and len(body.requests[-1][1]["cells"]) == 20


def test_out_of_blocks_the_rest_waits_and_build_what_you_have_builds_now():
    builds, body, clock, _ = make(inventory=NO_COBBLE, results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    assert "building" in run(builds.confirm("BuilderAlex", now=True))["message"]
    [done] = run(builds.on_body({"type": "build_done", "reason": "out_of_blocks", "placed": [[0, 65, 0]], "left": 19}))
    assert "carries on by himself once he has more cobblestone" in done.message
    assert done.say == "Cobblestone wall 20 long and 1 high: 1 of 20 placed. I'll finish it when I get 19 more cobblestone."
    builds._game._rcon.answers["data get entity Steve Inventory"] = COBBLE
    run(builds.tick())
    assert len(body.requests[-1][1]["cells"]) == 19  # the rest, not the block already there
    assert answer("just build what you have") == "build_now"


def test_only_walls_and_plain_blocks():
    builds, *_ = make()
    assert "a wall or a bridge" in run(builds.plan("BuilderAlex", "castle", 5, 2, "cobblestone"))["message"]
    assert "doesn't build with" in run(builds.plan("BuilderAlex", "wall", 5, 2, "gold blocks"))["message"]


def test_yes_builds_it_and_the_blocks_are_remembered_for_undo():
    builds, body, clock, moves = make()
    run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    started = run(builds.confirm("BuilderAlex"))
    assert started["ok"] and builds.busy
    assert body.requests[-1] == ("build", {"item": "cobblestone", "cells": PLANNED["cells"], "shape": "wall",
                                            "whole": PLANNED["cells"]})
    events = run(builds.on_body({"type": "build_done", "reason": "done", "placed": PLANNED["cells"], "left": 0}))
    assert "finished the cobblestone wall 2 long and 2 high: 3 blocks" in events[0].message
    assert not builds.busy and moves == ["BuilderAlex"], "back to whoever asked"
    run(builds.undo("BuilderAlex"))
    assert body.requests[-1] == ("unbuild", {"item": "cobblestone", "cells": PLANNED["cells"], "shape": "wall"})
    events = run(builds.on_body({"type": "build_done", "undo": True, "reason": "done", "removed": PLANNED["cells"], "left": 0}))
    assert "took down 3 cobblestone" in events[0].message
    assert not run(builds.undo("BuilderAlex"))["ok"], "nothing left to take down"


def test_called_away_mid_build_keeps_what_he_placed():
    builds, body, clock, moves = make()
    run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    events = run(builds.on_body({"type": "build_done", "reason": "stopped", "placed": [[1, 65, 0]], "left": 2}))
    assert "after 1 blocks because he was called away" in events[0].message
    assert moves == [], "whoever called him has him already"
    run(builds.undo("BuilderAlex"))
    assert body.requests[-1][1]["cells"] == [[1, 65, 0]], "only what he placed comes down"


def test_a_yes_too_late_or_without_a_plan_builds_nothing():
    builds, body, clock, _ = make()
    assert not run(builds.confirm("BuilderAlex"))["ok"]
    run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    clock.now += PLAN_KEEPS_S + 1
    assert not builds.waiting_for_yes("BuilderAlex")
    assert not run(builds.confirm("BuilderAlex"))["ok"]
    assert "build" not in [cmd for cmd, _ in body.requests]


def test_no_cancels():
    builds, *_ = make()
    run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    assert run(builds.cancel("BuilderAlex"))["ok"]
    assert not builds.waiting_for_yes("BuilderAlex")


def test_the_body_turning_it_down_is_passed_on():
    builds, *_ = make(results={"build": {"ok": False, "message": "already gathering sand"}})
    run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    assert run(builds.confirm("BuilderAlex")) == {"ok": False, "message": "already gathering sand"}
    assert not builds.busy


def test_taking_down_stops_without_a_pickaxe_and_the_rest_can_come_down_later():
    builds, body, *_ = make(results={"unbuild": {"ok": False, "reason": "need_tool",
                                                 "message": "he needs a wooden pickaxe to take down cobblestone"}})
    builds._store.add("BuilderAlex", "cobblestone", PLANNED["cells"])
    assert "wooden pickaxe" in run(builds.undo("BuilderAlex"))["message"]
    assert not builds.busy
    body.results["unbuild"] = {"ok": True, "message": "taking down"}
    run(builds.undo("BuilderAlex"))
    events = run(builds.on_body({"type": "build_done", "undo": True, "reason": "need_tool", "removed": [[1, 66, 0]], "left": 2}))
    assert "pickaxe broke" in events[0].message and "the rest is still standing" in events[0].message
    run(builds.undo("BuilderAlex"))
    assert body.requests[-1][1]["cells"] == [[1, 65, 0], [2, 65, 0]]


TWELVE = 'Steve has the following entity data: [{count: 12, Slot: 0b, id: "minecraft:cobblestone"}]'


def test_a_gather_that_finds_nothing_asks_before_building_what_he_had():
    """Playtest: 12 of 20, no bare stone nearby; the wall went up with his 12, said to be "20 to go"."""
    builds, body, clock, _ = make(inventory=TWELVE, results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    assert run(builds.confirm("BuilderAlex"))["gather"] == ("cobblestone", 8)
    [news] = run(builds.gathered("BuilderAlex", "found none because there's no bare cliff within 48 blocks"))
    assert "no bare cliff" in news.message and "12 of the 20 cobblestone" in news.message
    assert news.say == "I have 12 of the 20 cobblestone. Shall I build those 12 now, and the rest when I get 8 more?"
    assert run(builds.tick()) == [], "the 12 he had before aren't news"
    assert "build" not in [c for c, _ in body.requests]
    started = run(builds.confirm("BuilderAlex"))  # "yes"
    assert "12 of its 20 blocks with what he has, the other 8 when he has them" in started["message"]
    assert len(body.requests[-1][1]["cells"]) == 20


def test_no_to_building_what_he_has_keeps_the_wall_waiting():
    builds, body, clock, _ = make(inventory=TWELVE, results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.gathered("BuilderAlex", "found none because there's no bare cliff within 48 blocks"))
    assert "waits for 8 more cobblestone" in run(builds.cancel("BuilderAlex"))["message"]
    builds._game._rcon.answers["data get entity Steve Inventory"] = COBBLE  # 8 more given
    assert run(builds.tick()) == [] and builds.busy and body.requests[-1][0] == "build"


def test_a_gather_with_enough_builds_straight_away():
    builds, body, clock, _ = make(inventory=TWELVE, results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    builds._game._rcon.answers["data get entity Steve Inventory"] = COBBLE  # 20 now
    [news] = run(builds.gathered("BuilderAlex", "gathered all 8 cobblestone"))
    assert "building the cobblestone wall 20 long and 1 high now: 20 blocks" in news.message and builds.busy
    assert run(builds.tick()) == []


def test_a_gather_that_finds_nothing_with_none_to_start_with_just_waits():
    builds, body, clock, _ = make(inventory='Steve has the following entity data: []', results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    [news] = run(builds.gathered("BuilderAlex", "found none because there's no bare cliff within 48 blocks"))
    assert "waits until someone gives him some" in news.message and not news.say
    assert not builds.waiting_for_yes("BuilderAlex")


def test_called_back_with_all_the_blocks_he_asks_before_building():
    builds, body, clock, _ = make(inventory=TWELVE, results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    builds._game._rcon.answers["data get entity Steve Inventory"] = COBBLE
    [news] = run(builds.gathered("BuilderAlex", "stopped after 8 of 8 cobblestone because he was called back", True))
    assert news.say == "I have all 20 cobblestone for the wall. Shall I build it now?" and not builds.busy
    assert "building" in run(builds.confirm("BuilderAlex"))["message"]


def test_start_the_wall_carries_on_with_the_waiting_one():
    """Playtest: "ok start the wall" planned a new 8 by 2 wall instead of the 10 by 3 one waiting."""
    builds, body, clock, _ = make(inventory=TWELVE, results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.gathered("BuilderAlex", "found none because there's no bare cliff within 48 blocks"))
    clock.now += PLAN_KEEPS_S + 1  # the question has lapsed; the wall still waits
    assert builds.waiting_for_blocks("BuilderAlex") and not builds.waiting_for_yes("BuilderAlex")
    assert carry_on_answer("ok start the wall") == "confirm_build"
    assert carry_on_answer("ok") is None, "a stray ok isn't about the wall"
    assert carry_on_answer("get the cobble first") == "gather_for_build"
    started = run(builds.confirm("BuilderAlex"))
    assert "12 of its 20 blocks" in started["message"] and len(body.requests[-1][1]["cells"]) == 20


def test_start_the_wall_with_no_blocks_goes_to_gather_them():
    builds, body, clock, _ = make(inventory='Steve has the following entity data: []', results={"plan_build": MANY})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.gathered("BuilderAlex", "stopped after 0 of 20 cobblestone because he was called back", True))
    assert run(builds.carry_on("BuilderAlex"))["gather"] == ("cobblestone", 20)


FOUR = 'Steve has the following entity data: [{count: 4, Slot: 0b, id: "minecraft:cobblestone"}]'
CHEST_30 = '[{count: 30, Slot: 0b, id: "minecraft:cobblestone"}, {count: 15, Slot: 1b, id: "minecraft:glass"}]'
CHEST_10 = '[{count: 10, Slot: 0b, id: "minecraft:cobblestone"}]'


def test_short_of_blocks_he_takes_them_from_the_storage_chest():
    builds, body, clock, _ = make(inventory=FOUR, results={"plan_build": MANY, "withdraw": {"ok": True, "took": 16}},
                                  chest=CHEST_30)
    planned = run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    assert planned["say"] == ("That's 20 cobblestone. I have 4 and the storage chest has 30. "
                              "Shall I take 16 from the storage chest and build it?")
    started = run(builds.confirm("BuilderAlex"))
    assert "with 16 cobblestone from the storage chest: 20 blocks" in started["message"]
    assert body.requests[-2] == ("withdraw", {"x": 5, "y": 64, "z": 5, "item": "cobblestone", "count": 16})
    assert body.requests[-1] == ("build", {"item": "cobblestone", "cells": MANY["cells"], "shape": "wall",
                                            "whole": MANY["cells"]})
    assert builds.current[1].fetched == 16


def test_the_chest_first_then_gathering_the_rest():
    builds, body, clock, _ = make(inventory=FOUR, results={"plan_build": MANY, "withdraw": {"ok": True, "took": 10}},
                                  chest=CHEST_10)
    planned = run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    assert planned["say"] == ("That's 20 cobblestone. I have 4 and the storage chest has 10. Shall I take 10 from "
                              "the storage chest, gather 6 more, and then build it? (Or say 'build what you have' "
                              "for 14 blocks now.)")
    need = run(builds.confirm("BuilderAlex"))
    assert need["gather"] == ("cobblestone", 6) and "takes 10 from the storage chest" in need["message"]
    assert "withdraw" not in [c for c, _ in body.requests], "the chest comes last, just before building"
    builds._game._rcon.answers["data get entity Steve Inventory"] = (
        'Steve has the following entity data: [{count: 10, Slot: 0b, id: "minecraft:cobblestone"}]')  # gathered 6
    [news] = run(builds.gathered("BuilderAlex", "gathered all 6 cobblestone"))
    assert "with 10 cobblestone from the storage chest" in news.message
    assert [c for c, _ in body.requests][-2:] == ["withdraw", "build"]


def test_chest_far_away_he_hops_over_and_back_to_the_wall():
    """Playtest: hopped to a chest 300 blocks off, the leash pulled him back mid-withdrawal and the wall
    was "done" with nothing placed."""
    builds, body, clock, _ = make(inventory=FOUR, chest=CHEST_30, results={"plan_build": MANY})
    answers = iter([{"ok": False, "reason": "far", "message": "too far"}, {"ok": True, "took": 16}])
    original = body.request

    async def request(cmd, timeout=5.0, **params):
        if cmd == "withdraw":
            body.requests.append((cmd, params))
            assert builds.busy, "busy while fetching: the leash leaves him be"
            answer = next(answers)
            if answer.get("took"):
                took(builds, "cobblestone", answer["took"])
            return answer
        return await original(cmd, timeout, **params)

    body.request = request
    tps = []

    async def teleport_bot_near(x, y, z):
        tps.append((x, y, z))

    builds._game.teleport_bot_near = teleport_bot_near
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    assert tps == [(5, 64, 5), tuple(MANY["cells"][0])], "over to the chest, then back to the wall"
    assert [c for c, _ in body.requests].count("withdraw") == 2 and body.requests[-1][0] == "build"


def test_the_chest_emptied_meanwhile_and_he_has_none():
    builds, body, clock, _ = make(inventory='Steve has the following entity data: []', chest=CHEST_30,
                                  results={"plan_build": MANY, "withdraw": {"ok": False, "took": 0, "message": "none"}})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    result = run(builds.confirm("BuilderAlex"))
    assert not result["ok"] and "had none left" in result["message"]
    assert not builds.busy and builds.waiting_for_blocks("BuilderAlex")
    assert "build" not in [c for c, _ in body.requests]


def test_blocks_from_the_chest_go_back_when_its_taken_down():
    builds, body, clock, moves = make(inventory=FOUR, chest=CHEST_30, results={
        "plan_build": MANY, "withdraw": {"ok": True, "took": 16}, "deposit": {"ok": True, "stored": {"cobblestone": 16}}})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.on_body({"type": "build_done", "reason": "done", "placed": MANY["cells"], "left": 0}))
    assert "putting the 16 that came from the storage chest back" in run(builds.undo("BuilderAlex"))["message"]
    [done] = run(builds.on_body({"type": "build_done", "undo": True, "reason": "done", "removed": MANY["cells"],
                                 "left": 0}))
    assert body.requests[-1] == ("deposit", {"x": 5, "y": 64, "z": 5, "items": ["cobblestone"],
                                             "limit": {"cobblestone": 16}})
    assert "put 16 back in the storage chest" in done.message and not builds.busy


def test_enough_of_his_own_and_the_chest_isnt_mentioned():
    builds, body, *_ = make(results={"plan_build": PLANNED}, chest=CHEST_30)
    planned = run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    assert planned["say"] == "That's 3 cobblestone, and I have them. Shall I build it?"
    run(builds.confirm("BuilderAlex"))
    assert "withdraw" not in [c for c, _ in body.requests]


def test_without_a_storage_chest_nothing_changes():
    builds, body, clock, _ = make(inventory=FOUR, results={"plan_build": MANY})
    planned = run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    assert "storage chest" not in planned["say"]
    run(builds.confirm("BuilderAlex", now=True))
    assert "fetch" not in body.requests[-1][1]
    run(builds.on_body({"type": "build_done", "reason": "out_of_blocks", "placed": MANY["cells"][:4], "left": 16}))
    run(builds.undo("BuilderAlex"))
    assert "give_back" not in body.requests[-1][1]


def test_the_build_store_gains_the_from_chest_column(tmp_path):
    import sqlite3
    db = tmp_path / "builds.sqlite"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE builds (id INTEGER PRIMARY KEY, player TEXT, item TEXT, cells TEXT, at REAL)")
    old.execute("INSERT INTO builds (player, item, cells, at) VALUES ('BuilderAlex', 'cobblestone', '[[1, 65, 0]]', 0)")
    old.commit()
    old.close()
    built = BuildStore(db).last("BuilderAlex")
    assert built.cells == [[1, 65, 0]] and built.from_chest == 0


BRIDGE = {"ok": True, "way": "east", "length": 5, "height": 1, "blocked": 0, "message": "a bridge",
          "cells": [[i, 64, 0] for i in range(1, 6)]}


def test_a_bridge_is_as_long_as_the_gap():
    builds, body, *_ = make(results={"plan_build": BRIDGE})
    planned = run(builds.plan("BuilderAlex", "plain_bridge", 0, 0, "cobblestone"))
    assert "cobblestone bridge 5 long running east from Alex: 5 blocks" in planned["message"]
    assert planned["say"] == "A cobblestone bridge 5 long, running east from you. That's 5 cobblestone, and I have them. Shall I build it?"
    assert body.requests[0] == ("plan_build", {"shape": "bridge", "username": "BuilderAlex", "length": 8, "height": 2})
    run(builds.confirm("BuilderAlex"))
    assert body.requests[-1][1]["shape"] == "bridge" and body.requests[-1][1]["cells"] == BRIDGE["cells"]


def test_the_body_turning_a_bridge_down_is_said_plainly():
    builds, *_ = make(results={"plan_build": {"ok": False, "message": "there's lava in the way, and bridges over lava are too dangerous"}})
    refused = run(builds.plan("BuilderAlex", "plain_bridge", 0, 0, "cobblestone"))
    assert not refused["ok"] and "don't repeat" not in refused["message"]
    assert refused["say"] == "I can't build a bridge here: there's lava in the way, and bridges over lava are too dangerous."


def test_fallen_off_the_end_the_rest_waits_for_carry_on():
    builds, body, *_ = make(results={"plan_build": BRIDGE})
    run(builds.plan("BuilderAlex", "plain_bridge", 0, 0, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    [done] = run(builds.on_body({"type": "build_done", "reason": "fell", "placed": BRIDGE["cells"][:2], "left": 3}))
    assert "fell off the end" in done.message and "carry on" in done.message
    assert done.say == "Cobblestone bridge 5 long: 2 of 5 placed. I fell off the end: say 'carry on' and I'll finish it."
    assert run(builds.tick()) == [], "not by himself: he has the same blocks as before"
    assert carry_on_answer("carry on with the bridge") == "confirm_build"
    run(builds.confirm("BuilderAlex"))
    assert body.requests[-1][1]["cells"] == BRIDGE["cells"][2:], "the rest, from where he fell"


def test_the_body_saying_it_took_blocks_the_server_never_gave_isnt_believed():
    """Playtest: the body "took 11", the server never handed them over, and he ran out after 6."""
    builds, body, clock, _ = make(inventory=FOUR, results={"plan_build": MANY}, chest=CHEST_30)

    async def request(cmd, timeout=5.0, **params):
        body.requests.append((cmd, params))
        if cmd == "withdraw":
            return {"ok": True, "took": 16}  # the server's count doesn't change
        return MANY if cmd == "plan_build" else {"ok": True, "message": "ok"}

    body.request = request
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    started = run(builds.confirm("BuilderAlex"))
    assert [c for c, _ in body.requests].count("withdraw") == 2, "one more try"
    assert "storage chest" not in started["message"] and "4 of its 20 blocks" in started["message"]


def test_out_of_blocks_with_more_in_the_chest_he_goes_back_for_them():
    builds, body, clock, _ = make(inventory=FOUR, results={"plan_build": MANY, "withdraw": {"ok": True, "took": 16}},
                                  chest=CHEST_30)
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    builds._game._rcon.answers["data get entity Steve Inventory"] = 'Steve has the following entity data: []'
    [done] = run(builds.on_body({"type": "build_done", "reason": "out_of_blocks", "placed": MANY["cells"][:6],
                                 "left": 14}))
    assert done.say.endswith("I'm getting 14 more cobblestone from the storage chest.")
    assert run(builds.tick()) == [] and builds.busy, "off to the chest by himself, then building"
    assert [c for c, _ in body.requests][-2:] == ["withdraw", "build"]
    assert body.requests[-1][1]["cells"] == MANY["cells"][6:]


def test_get_them_from_the_chest_carries_on_the_waiting_build():
    assert carry_on_answer("get them from the storage chest") == "confirm_build"
    assert carry_on_answer("take some from the chest") == "confirm_build"


def test_a_bridge_is_taken_down_as_a_bridge_and_lost_blocks_are_said():
    """Playtest: taking a bridge down like a wall, he walked off it into the river."""
    builds, body, *_ = make(results={"plan_build": BRIDGE, "deposit": {"ok": True, "stored": {"cobblestone": 3}}},
                            chest=CHEST_30)
    run(builds.plan("BuilderAlex", "plain_bridge", 0, 0, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.on_body({"type": "build_done", "reason": "done", "placed": BRIDGE["cells"], "left": 0}))
    run(builds.undo("BuilderAlex"))
    assert body.requests[-1] == ("unbuild", {"item": "cobblestone", "cells": BRIDGE["cells"], "shape": "bridge"})
    [done] = run(builds.on_body({"type": "build_done", "undo": True, "reason": "done", "removed": BRIDGE["cells"],
                                 "left": 0, "picked": 3}))
    assert "picked up 3; the other 2 fell where he couldn't get them" in done.message


def test_the_build_store_gains_the_shape_column(tmp_path):
    import sqlite3
    db = tmp_path / "builds.sqlite"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE builds (id INTEGER PRIMARY KEY, player TEXT, item TEXT, cells TEXT, at REAL, "
                "from_chest INTEGER NOT NULL DEFAULT 0)")
    old.execute("INSERT INTO builds (player, item, cells, at) VALUES ('BuilderAlex', 'cobblestone', '[[1, 65, 0]]', 0)")
    old.commit()
    old.close()
    assert BuildStore(db).last("BuilderAlex").shape == "wall"


def test_routine_build_news_is_said_word_for_word():
    """Playtest: the model had the bridge "9 blocks strong" before a block was down."""
    builds, body, *_ = make(results={"plan_build": BRIDGE})
    run(builds.plan("BuilderAlex", "plain_bridge", 0, 0, "cobblestone"))
    started = run(builds.confirm("BuilderAlex"))
    assert started["plain"] and started["say"] == "Starting the cobblestone bridge 5 long now."
    [done] = run(builds.on_body({"type": "build_done", "reason": "done", "placed": BRIDGE["cells"], "left": 0}))
    assert done.plain and done.say == "Done: the cobblestone bridge 5 long, 5 blocks."
    taking = run(builds.undo("BuilderAlex"))
    assert taking["plain"] and taking["say"] == "Taking down the cobblestone bridge: 5 blocks."
    [down] = run(builds.on_body({"type": "build_done", "undo": True, "reason": "done", "removed": BRIDGE["cells"],
                                 "left": 0, "picked": 1}))
    assert down.plain and down.say == "Took down 5 cobblestone and picked up 1; the other 4 fell where I couldn't get them."


def walled(station="stonecutter"):
    cells = []
    for x in (1, 2):
        cells += [[x, 64, 0, None, "deck"], [x, 64, 1, None, "side"], [x, 64, -1, None, "side"],
                  [x, 65, 1, None, "wall"], [x, 65, -1, None, "wall"]]
    return {"ok": True, "way": "east", "length": 2, "height": 1, "blocked": 0, "message": "a bridge",
            "cells": cells, "workstation": station}


def test_a_bridge_has_walls_unless_they_ask_for_a_plain_one():
    assert bridge_shape("steve build a bridge here", "bridge") == "bridge"
    assert bridge_shape("build a plain bridge", "bridge") == "plain_bridge"
    assert bridge_shape("a simple bridge across please", "bridge") == "plain_bridge"
    assert bridge_shape("build a plain wall", "wall") == "wall"


def test_a_walled_bridge_counts_the_walls_and_makes_them_before_building():
    builds, body, *_ = make(results={"plan_build": walled(), "make": {"ok": True, "made": 4}})
    planned = run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone"))
    assert body.requests[0][1]["shape"] == "walled_bridge"
    assert planned["say"] == ("A cobblestone bridge 2 long with walls, running east from you. "
                              "That's 10 cobblestone: 6 for the deck and 4 to make 4 cobblestone walls for the sides "
                              "at the stonecutter, and I have them. Shall I build it?")
    run(builds.confirm("BuilderAlex"))
    assert body.requests[-2] == ("make", {"item": "cobblestone_wall", "count": 4, "from": "cobblestone"})
    cmd, sent = body.requests[-1]
    assert cmd == "build" and sent["shape"] == "walled_bridge"
    assert sent["cells"][:5] == [[1, 64, 0, "cobblestone", "deck"], [1, 64, 1, "cobblestone", "side"],
                                 [1, 64, -1, "cobblestone", "side"], [1, 65, 1, "cobblestone_wall", "wall"],
                                 [1, 65, -1, "cobblestone_wall", "wall"]]


def test_at_a_crafting_table_walls_come_six_at_a_time():
    builds, *_ = make(results={"plan_build": walled("crafting_table")})
    planned = run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone"))
    assert "That's 12 cobblestone: 6 for the deck and 6 to make 4 cobblestone walls" in planned["say"]


def test_no_table_or_stonecutter_he_asks_for_one():
    builds, *_ = make(results={"plan_build": walled(None)})
    refused = run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone"))
    assert not refused["ok"] and "crafting table or a stonecutter near here" in refused["say"]
    assert not builds.waiting_for_yes("BuilderAlex")


def test_no_wall_block_of_that_material():
    builds, body, *_ = make(results={"plan_build": walled()})
    refused = run(builds.plan("BuilderAlex", "bridge", 0, 0, "glass"))
    assert not refused["ok"] and "plain bridge from glass" in refused["say"] and not body.requests


def test_the_table_gone_by_the_time_he_builds_he_asks_and_it_waits():
    builds, body, *_ = make(results={"plan_build": walled(), "make": {"ok": False, "reason": "no_table"}})
    run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone"))
    result = run(builds.confirm("BuilderAlex"))
    assert not result["ok"] and result["say"].endswith("Put one down and say 'carry on'.")
    assert "build" not in [c for c, _ in body.requests] and not builds.busy
    assert builds.waiting_for_blocks("BuilderAlex")


def test_they_can_say_which_way_the_bridge_goes():
    """Playtest: he read them as facing south (they'd turned to him) and built behind them."""
    assert asked_way("build a bridge to the north") == "north"
    assert asked_way("steve build a bridge here") is None
    builds, body, *_ = make(results={"plan_build": walled()})
    run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone", way="north"))
    assert body.requests[0][1]["way"] == "north"


def test_back_from_a_far_chest_he_lands_on_the_bank_not_beside_the_first_block():
    builds, body, *_ = make(inventory=FOUR, chest=CHEST_30, results={
        "plan_build": BRIDGE, "withdraw": {"ok": True, "took": 1}})
    replies = iter([{"ok": False, "reason": "far"}, {"ok": True, "took": 1}])
    original = body.request

    async def request(cmd, timeout=5.0, **params):
        if cmd == "withdraw":
            result = next(replies)
            body.requests.append((cmd, params))
            if result.get("took"):
                took(builds, "cobblestone", 1)
            return result
        return await original(cmd, timeout, **params)

    body.request = request
    builds._game._rcon.passes = ["execute positioned 0.5 65 0.5"]  # room to stand on the bank
    run(builds.plan("BuilderAlex", "plain_bridge", 0, 0, "cobblestone"))
    run(builds.confirm("BuilderAlex", now=True))
    sent = builds._game._rcon.sent
    assert "execute positioned 0.5 65 0.5 run tp Steve ~ ~ ~" in sent, \
        "on the bank at 0 64 0, behind the first block at 1 64 0"


# ---- review fixes (PR 13) ----

def test_a_yes_with_another_command_is_left_to_the_model():
    assert answer("ok come here Steve") is None, "a command, not a yes to the build"
    assert answer("yes please Steve, go for it") == "confirm_build"
    assert answer("ok build the wall") == "confirm_build"
    assert answer("yes, build a bridge to the north") is None, "a new build"
    assert carry_on_answer("yes, build a bridge to the north") is None
    assert carry_on_answer("ok carry on with the wall") == "confirm_build"


def test_dont_use_the_chest_is_no_go_ahead():
    assert carry_on_answer("don't take anything from the chest") is None
    assert carry_on_answer("leave the stuff in the chest") is None
    assert carry_on_answer("get them from the storage chest") == "confirm_build"


FORTY = 'Steve has the following entity data: [{count: 40, Slot: 0b, id: "minecraft:cobblestone"}]'


def test_out_of_walls_with_too_few_blocks_to_make_more_it_waits_rather_than_restarting():
    """Review: 2 cobblestone left, so no walls could be made: it restarted forever, 0 placed each time."""
    two = 'Steve has the following entity data: [{count: 2, Slot: 0b, id: "minecraft:cobblestone"}]'
    five = walled()
    five["cells"] = [[x, *c[1:]] for x in range(1, 6) for c in walled()["cells"][:5]]  # 5 slices: 25 cells, 10 walls
    builds, body, *_ = make(inventory=FORTY, results={"plan_build": five, "make": {"ok": True, "made": 10}})
    run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    builds._game._rcon.answers["data get entity Steve Inventory"] = two
    cells = body.requests[-1][1]["cells"]
    [done] = run(builds.on_body({"type": "build_done", "reason": "out_of_blocks", "placed": cells[:3], "left": 7}))
    assert "making more" not in done.say and "when I get" in done.say
    sent = len(body.requests)
    assert run(builds.tick()) == [] and len(body.requests) == sent, "no restart: he has no more than before"


def test_out_of_walls_after_placing_nothing_it_does_not_go_round_again():
    builds, body, *_ = make(results={"plan_build": walled(), "make": {"ok": True, "made": 4}})
    run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    [done] = run(builds.on_body({"type": "build_done", "reason": "out_of_blocks", "placed": [], "left": 10}))
    assert "making more" not in done.say


def test_a_bridge_carried_on_still_knows_the_whole_bridge():
    """Review: carried on with the cells left, he lost the bridge's line and placed from the water."""
    builds, body, *_ = make(results={"plan_build": BRIDGE})
    run(builds.plan("BuilderAlex", "plain_bridge", 0, 0, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    assert body.requests[-1][1]["whole"] == BRIDGE["cells"]
    run(builds.on_body({"type": "build_done", "reason": "fell", "placed": BRIDGE["cells"][:4], "left": 1}))
    run(builds.confirm("BuilderAlex"))
    sent = body.requests[-1][1]
    assert sent["cells"] == BRIDGE["cells"][4:] and sent["whole"] == BRIDGE["cells"]


def test_a_yes_while_hes_out_on_an_errand_waits_for_him():
    """Review: teleported to the chest mid-errand, then the body refused and the plan was lost."""
    builds, body, *_ = make(inventory=FOUR, chest=CHEST_30, results={"withdraw": {"ok": True, "took": 16}})
    out = [True]
    builds._errand_out = lambda: out[0]
    run(builds.plan("BuilderAlex", "wall", 3, 1, "cobblestone"))
    said = run(builds.confirm("BuilderAlex"))
    assert said["ok"] and "when he's back" in said["message"]
    assert [c for c, _ in body.requests] == ["plan_build"], "no hop to the chest, no build"
    out[0] = False
    run(builds.tick())
    assert [c for c, _ in body.requests][-1] == "build", "back from the errand: he builds it"


def test_a_build_the_body_refuses_is_kept():
    builds, body, *_ = make(results={"build": {"ok": False, "message": "already gathering sand"}})
    run(builds.plan("BuilderAlex", "wall", 3, 1, "cobblestone"))
    assert not run(builds.confirm("BuilderAlex"))["ok"]
    assert builds.waiting_for_blocks("BuilderAlex")


def test_undo_puts_back_only_the_chests_kind_of_block():
    builds, body, clock, moves = make(inventory=FOUR, chest=CHEST_30, results={
        "plan_build": MANY, "withdraw": {"ok": True, "took": 16}, "deposit": {"ok": True, "stored": {"cobblestone": 9}}})
    run(builds.plan("BuilderAlex", "wall", 20, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.on_body({"type": "build_done", "reason": "done", "placed": MANY["cells"], "left": 0}))
    run(builds.undo("BuilderAlex"))
    run(builds.on_body({"type": "build_done", "undo": True, "reason": "done", "removed": MANY["cells"], "left": 0,
                        "picked": 20, "picked_by": {"cobblestone": 9, "cobblestone_wall": 11}}))
    assert body.requests[-1][1]["limit"] == {"cobblestone": 9}


def test_no_to_building_what_he_has_says_what_hes_short_of():
    """Review: it said cells - blocks he had; a walled bridge at a table takes 12 blocks for 10 cells."""
    builds, *_ = make(inventory=FOUR, results={"plan_build": walled("crafting_table")})
    run(builds.plan("BuilderAlex", "bridge", 0, 0, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.gathered("BuilderAlex", "found none because there's no bare cliff within 48 blocks"))
    assert "waits for 8 more cobblestone" in run(builds.cancel("BuilderAlex"))["message"]


TALL = {**PLANNED, "cells": [[1, 65, 0], [1, 66, 0], [1, 69, 0, None, "high"]], "climb": 4}
WITH_DIRT = ('Steve has the following entity data: [{count: 20, Slot: 0b, id: "minecraft:cobblestone"}, '
             '{count: 6, Slot: 1b, id: "minecraft:dirt"}]')


def test_a_tall_wall_says_what_he_climbs_on():
    builds, body, *_ = make(inventory=WITH_DIRT, results={"plan_build": TALL})
    planned = run(builds.plan("BuilderAlex", "wall", 5, 8, "cobblestone"))
    assert planned["say"] == ("That's 3 cobblestone, and I have them. I climb on 4 dirt for the top rows and take it "
                              "away after. Shall I build it?")
    run(builds.confirm("BuilderAlex"))
    assert body.requests[-1][1]["cells"][2] == [1, 69, 0, None, "high"], "the body knows which rows need a pillar"


JUST_ENOUGH = 'Steve has the following entity data: [{count: 5, Slot: 0b, id: "minecraft:cobblestone"}]'


def test_nothing_to_climb_on_he_says_so_instead():
    builds, *_ = make(inventory=JUST_ENOUGH, results={"plan_build": TALL})
    refused = run(builds.plan("BuilderAlex", "wall", 5, 8, "cobblestone"))
    assert not refused["ok"] and refused["say"].startswith("For a wall 8 high I need 4 blocks to climb on")
    assert not builds.waiting_for_yes("BuilderAlex")


def test_dirt_to_climb_on_comes_from_the_storage_chest():
    chest = '[{count: 30, Slot: 0b, id: "minecraft:dirt"}]'
    builds, body, *_ = make(inventory=JUST_ENOUGH, chest=chest,
                            results={"plan_build": TALL, "withdraw": {"ok": True, "took": 4}})
    planned = run(builds.plan("BuilderAlex", "wall", 5, 8, "cobblestone"))
    assert "I climb on 4 dirt for the top rows (4 from the storage chest)" in planned["say"]
    run(builds.confirm("BuilderAlex"))
    assert ("withdraw", {"x": 5, "y": 64, "z": 5, "item": "dirt", "count": 4}) in body.requests
    assert body.requests[-1][0] == "build"


def test_a_worn_pickaxe_is_said_before_and_a_broken_one_after():
    """Playtest: his pickaxe broke taking down a tall wall, and he dug on by hand, slowly, for nothing."""
    builds, body, *_ = make(results={"unbuild": {"ok": True, "message": "taking down", "uses": 2}})
    run(builds.plan("BuilderAlex", "wall", 2, 2, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    run(builds.on_body({"type": "build_done", "reason": "done", "placed": PLANNED["cells"], "left": 0}))
    taking = run(builds.undo("BuilderAlex"))
    assert taking["say"].endswith("My pickaxe has about 2 uses left, so give me another to finish it.")
    [stopped] = run(builds.on_body({"type": "build_done", "undo": True, "reason": "need_tool",
                                    "removed": PLANNED["cells"][:2], "left": 1, "picked": 2}))
    assert stopped.plain and stopped.say == ("My pickaxe broke with 1 still standing. Give me another pickaxe and say "
                                             "'take it down' to finish.")
    assert builds._store.last("BuilderAlex").cells == PLANNED["cells"][2:], "the rest can still come down"


def test_a_tall_wall_shorter_than_asked_says_so_first():
    tall = {**PLANNED, "length": 3, "cut": "steps", "climb": 0}
    builds, *_ = make(results={"plan_build": tall})
    planned = run(builds.plan("BuilderAlex", "wall", 10, 4, "cobblestone"))
    assert planned["say"].startswith("It can only be 3 long: after that the ground steps up or down too much for me "
                                     "to walk along the top.")
    assert "wall 3 long and 4 high" in planned["message"]


def test_a_body_restart_mid_build_starts_it_again():
    builds, body, *_ = make()
    run(builds.plan("BuilderAlex", "wall", 3, 1, "cobblestone"))
    run(builds.confirm("BuilderAlex"))
    assert builds.busy
    builds.lost()
    assert not builds.busy and builds.waiting_for_blocks("BuilderAlex")
    run(builds.tick())
    assert builds.busy and body.requests[-1][0] == "build" and body.requests[-1][1]["cells"] == PLANNED["cells"]


def test_a_yes_with_a_typo_is_still_a_yes():
    for said in ("yyes", "yess", "ya", "yeah!", "yea sure"):
        assert answer(said) == "confirm_build", said
    assert answer("yellow wall instead") is None


def test_the_question_goes_out_on_its_own_and_status_says_its_only_planned():
    builds, *_ = make()
    planned = run(builds.plan("BuilderAlex", "wall", 3, 1, "cobblestone"))
    assert planned["plain"], "no reply of the model's own ('Wall's up') before the question"
    assert "only planned: nothing is built" in builds.status()
    run(builds.confirm("BuilderAlex"))
    assert builds.status().startswith("Steve is building the cobblestone wall")


def test_the_walls_own_blocks_are_not_counted_twice_to_climb_on():
    # 5 cobblestone: 3 for the wall leaves 2, not the 4 the pillar takes; with 7, 4 are spare
    builds, *_ = make(inventory=JUST_ENOUGH, results={"plan_build": TALL})
    assert not run(builds.plan("BuilderAlex", "wall", 5, 8, "cobblestone"))["ok"]
    seven = JUST_ENOUGH.replace("count: 5", "count: 7")
    builds, *_ = make(inventory=seven, results={"plan_build": TALL})
    assert "I climb on 4 cobblestone" in run(builds.plan("BuilderAlex", "wall", 5, 8, "cobblestone"))["say"]
