import asyncio

import pytest

from brain.errands import ERRAND_MAX_S, ErrandStore, Errands, GatherBook
from brain.game import Game
from brain.knowledge import Knowledge
from brain.tools import Toolbox


class FakeRcon:
    def __init__(self, answers: dict[str, str]):
        self.answers, self.sent = answers, []

    async def command(self, command: str) -> str:
        self.sent.append(command)
        return self.answers.get(command, "")


class FakeBody:
    def __init__(self, results=None):
        self.requests, self.results = [], dict(results or {})

    async def request(self, cmd, timeout=5.0, **params):
        self.requests.append((cmd, params))
        answer = self.results.get(cmd, {"ok": True, "message": "done"})
        return answer.pop(0) if isinstance(answer, list) else answer


ONLINE = "There are 2 of a max of 20 players online: Steve, BuilderAlex"
PICKAXE = 'Steve has the following entity data: [{count: 1, Slot: 0b, id: "minecraft:wooden_pickaxe"}]'
NOTHING = "Steve has the following entity data: []"
SAND = 'Steve has the following entity data: [{count: 16, Slot: 0b, id: "minecraft:sand"}]'
LOGS = ('Steve has the following entity data: [{count: 9, Slot: 0b, id: "minecraft:oak_log"}, '
        '{count: 5, Slot: 1b, id: "minecraft:birch_log"}]')
HERE = "{} has the following entity data: [10.0d, 64.0d, 10.0d]"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(answers=None, body=None, storage=None):
    rcon = FakeRcon({"list": ONLINE, "data get entity Steve Inventory": SAND,
                     "data get entity Steve Pos": HERE.format("Steve"),
                     "data get entity BuilderAlex Pos": HERE.format("BuilderAlex"), **(answers or {})})
    store = ErrandStore(":memory:")
    if storage:
        store.set_storage(*storage, "BuilderAlex")
    clock = Clock()
    errands = Errands(GatherBook.load(), store, body or FakeBody(), Game(rcon, "Steve"),
                      call=lambda n: {"BuilderAlex": "Alex"}.get(n, n), clock=clock)
    moves, given = [], []

    async def come_to(player):
        moves.append(player)
        return {"ok": True, "message": "walking"}

    async def give_back(player, item=""):
        given.append((player, item))
        return {"ok": True, "message": f"Steve put these back in {player}'s inventory: 16 {item}"}

    errands.connect(come_to, give_back)
    return errands, rcon, clock, moves, given


def run(coro):
    return asyncio.run(coro)


def test_book_finds_items_by_their_everyday_names():
    book = GatherBook.load()
    assert book.find("Sand").item == "sand"
    assert book.find("blocks of dirt").item == "dirt"
    assert book.find("cobble").item == "cobblestone"
    assert book.find("stone").item == "cobblestone"
    assert book.find("clay").item == "clay_ball"
    assert book.find("diamonds") is None


def test_book_refuses_diamonds_and_emeralds():
    with pytest.raises(ValueError):
        GatherBook({"diamond": {"blocks": ["diamond_ore"]}})
    with pytest.raises(ValueError):
        GatherBook({"shiny": {"blocks": ["deepslate_emerald_ore"]}})


def test_tools_must_be_good_enough():
    book = GatherBook({"iron": {"blocks": ["iron_ore"], "tool": "pickaxe", "tier": "stone"}})
    iron = book.find("iron")
    assert not iron.can_use("wooden_pickaxe")
    assert iron.can_use("stone_pickaxe") and iron.can_use("copper_pickaxe") and iron.can_use("netherite_pickaxe")
    assert not iron.can_use("stone_shovel")


def test_start_sends_the_body_off_with_the_blocks_to_dig():
    body = FakeBody()
    errands, *_ = make(body=body)
    result = run(errands.start("BuilderAlex", "sand", 20, "me"))
    assert result["ok"] and "20 sand" in result["message"]
    assert body.requests == [("gather", {"item": "sand", "items": ["sand"], "blocks": ["sand"], "count": 20,
                                         "how": "surface", "protect": []})]
    assert errands.busy


def test_diamonds_are_never_gathered():
    body = FakeBody()
    errands, *_ = make(body=body)
    result = run(errands.start("BuilderAlex", "diamonds", 5, "me"))
    assert not result["ok"] and "never" in result["message"]
    assert body.requests == []


def test_unknown_items_list_what_steve_can_gather():
    errands, *_ = make()
    result = run(errands.start("BuilderAlex", "wool", 5, "me"))
    assert not result["ok"] and "sand" in result["message"]


def test_counts_are_capped_at_a_stack():
    body = FakeBody()
    errands, *_ = make(body=body)
    run(errands.start("BuilderAlex", "dirt", 500, "me"))
    assert body.requests[0][1]["count"] == 64


def test_one_errand_at_a_time():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    assert not run(errands.start("BuilderAlex", "dirt", 5, "me"))["ok"]


def test_steve_asks_for_a_pickaxe_before_digging_stone():
    body = FakeBody()
    errands, *_ = make(body=body)
    result = run(errands.start("BuilderAlex", "cobblestone", 10, "me"))
    assert not result["ok"] and "pickaxe" in result["message"]
    assert body.requests == []
    errands, *_ = make({"data get entity Steve Inventory": PICKAXE}, body=body)
    assert run(errands.start("BuilderAlex", "cobblestone", 10, "me"))["ok"]


def test_chest_delivery_needs_a_storage_chest():
    errands, *_ = make()
    result = run(errands.start("BuilderAlex", "sand", 5, "chest"))
    assert not result["ok"] and "storage chest" in result["message"]


def test_the_storage_chest_is_protected():
    body = FakeBody()
    errands, *_ = make(body=body, storage=(1, 64, 2))
    run(errands.start("BuilderAlex", "sand", 5, "chest"))
    assert body.requests[0][1]["protect"] == [{"x": 1, "y": 64, "z": 2, "r": 8}]


def test_set_storage_uses_the_chest_the_player_looks_at():
    body = FakeBody({"look_target": {"ok": True, "message": "chest", "block": {"name": "chest", "x": 3, "y": 70, "z": -4}}})
    errands, *_ = make(body=body)
    assert run(errands.set_storage("BuilderAlex"))["ok"]
    assert errands._store.storage() == (3, 70, -4)


def test_finished_errand_is_handed_to_the_player():
    errands, rcon, clock, moves, given = make()
    run(errands.start("BuilderAlex", "sand", 16, "me"))
    events = run(errands.on_body({"type": "errand_done", "reason": "done", "item": "sand", "got": 16, "want": 16}))
    assert moves == ["BuilderAlex"] and given == [("BuilderAlex", "sand")]
    assert "gathered all 16 sand" in events[0].message
    assert not errands.busy


def test_finished_errand_goes_in_the_storage_chest():
    body = FakeBody({"deposit": {"ok": True, "message": "put 16 sand in the storage chest"}})
    errands, rcon, clock, moves, given = make(body=body, storage=(1, 64, 2))
    run(errands.start("BuilderAlex", "sand", 16, "chest"))
    events = run(errands.on_body({"type": "errand_done", "reason": "done", "item": "sand", "got": 16, "want": 16}))
    assert ("deposit", {"x": 1, "y": 64, "z": 2, "items": ["sand"]}) in body.requests
    assert moves == [] and given == []
    assert "storage chest" in events[0].message


def test_far_chest_teleports_then_tries_again():
    body = FakeBody({"deposit": [{"ok": False, "message": "couldn't walk there", "far": True},
                                 {"ok": True, "message": "put 16 sand in the storage chest"}]})
    errands, rcon, *_ = make(body=body, storage=(1, 64, 2))
    run(errands.start("BuilderAlex", "sand", 16, "chest"))
    run(errands.on_body({"type": "errand_done", "reason": "done", "item": "sand", "got": 16, "want": 16}))
    assert any(c.startswith("tp Steve") or " run tp Steve" in c for c in rcon.sent)
    assert [c for c, _ in body.requests].count("deposit") == 2


def test_full_chest_falls_back_to_handing_over():
    body = FakeBody({"deposit": {"ok": False, "message": "the storage chest is full"}})
    errands, rcon, clock, moves, given = make(body=body, storage=(1, 64, 2))
    run(errands.start("BuilderAlex", "sand", 16, "chest"))
    events = run(errands.on_body({"type": "errand_done", "reason": "done", "item": "sand", "got": 16, "want": 16}))
    assert given == [("BuilderAlex", "sand")] and "full" in events[0].message


def test_called_back_he_brings_what_he_has_to_whoever_called():
    errands, rcon, clock, moves, given = make()
    run(errands.start("BuilderAlex", "sand", 16, "me"))
    run(errands.recall("BuilderAlex"))
    events = run(errands.on_body({"type": "errand_done", "reason": "stopped", "item": "sand", "got": 5, "want": 16}))
    assert given == [("BuilderAlex", "sand")]
    assert "5 of 16" in events[0].message and "called back" in events[0].message


def test_told_to_stay_he_keeps_the_items():
    errands, rcon, clock, moves, given = make()
    run(errands.start("BuilderAlex", "sand", 16, "me"))
    errands.halt()
    events = run(errands.on_body({"type": "errand_done", "reason": "stopped", "item": "sand", "got": 5, "want": 16}))
    assert moves == [] and given == []
    assert "staying put" in events[0].message


def test_nothing_gathered_nothing_handed_over():
    errands, rcon, clock, moves, given = make()
    run(errands.start("BuilderAlex", "clay", 8, "me"))
    events = run(errands.on_body({"type": "errand_done", "reason": "none_left", "item": "clay_ball", "got": 0, "want": 8}))
    assert given == [] and "couldn't find any more" in events[0].message


def test_too_long_out_he_stops():
    body = FakeBody()
    errands, rcon, clock, *_ = make(body=body)
    run(errands.start("BuilderAlex", "sand", 64, "me"))
    run(errands.tick())
    assert ("stop_work", {}) not in body.requests
    clock.now += ERRAND_MAX_S + 1
    run(errands.tick())
    assert body.requests[-1] == ("stop_work", {})
    events = run(errands.on_body({"type": "errand_done", "reason": "stopped", "item": "sand", "got": 30, "want": 64}))
    assert "too long" in events[0].message


def test_progress_events_are_only_logged():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "sand", 16, "me"))
    assert run(errands.on_body({"type": "errand_progress", "item": "sand", "got": 3, "want": 16})) == []
    assert errands.busy


def test_toolbox_gather_cuts_the_leash_and_come_to_calls_him_back():
    body = FakeBody()
    errands, rcon, *_ = make(body=body)
    box = Toolbox(body, errands._game, Knowledge.load(), errands=errands)
    asyncio.run(box.run("follow", {"player": "BuilderAlex"}, "BuilderAlex"))
    assert box.following() == "BuilderAlex"
    assert asyncio.run(box.run("gather", {"item": "sand", "count": 8}, "BuilderAlex"))["ok"]
    assert box.following() is None  # no leash teleporting him back mid-errand
    asyncio.run(box.run("come_to", {"player": "BuilderAlex"}, "BuilderAlex"))
    assert errands.current.bring_to == "BuilderAlex"


def test_errand_that_ends_before_the_body_answers_is_still_finished():
    """The body can emit errand_done (nothing to dig, no room) before its reply to `gather` arrives."""
    errands, rcon, clock, moves, given = make()
    events = []

    class QuickBody(FakeBody):
        async def request(self, cmd, timeout=5.0, **params):
            if cmd == "gather":
                events.extend(await errands.on_body({"type": "errand_done", "reason": "full", "item": "sand",
                                                     "got": 0, "want": 5}))
            return await super().request(cmd, timeout, **params)

    errands._body = QuickBody()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    assert not errands.busy
    assert "pockets are full" in events[0].message


def test_stone_comes_from_cliff_faces_not_pits():
    assert GatherBook.load().find("cobblestone").how == "face"
    assert GatherBook.load().find("dirt").how == "surface"


def test_given_the_missing_tool_he_sets_off_by_himself():
    body = FakeBody()
    errands, rcon, clock, *_ = make(body=body)
    assert not run(errands.start("BuilderAlex", "cobblestone", 10, "me"))["ok"]
    rcon.answers["data get entity Steve Inventory"] = PICKAXE
    result = run(errands.got_tool())
    assert result["ok"] and errands.busy
    assert body.requests[-1][0] == "gather"
    assert run(errands.got_tool()) is None  # only once


def test_a_tool_given_much_later_doesnt_start_an_old_errand():
    errands, rcon, clock, *_ = make()
    run(errands.start("BuilderAlex", "cobblestone", 10, "me"))
    rcon.answers["data get entity Steve Inventory"] = PICKAXE
    clock.now += 301
    assert run(errands.got_tool()) is None and not errands.busy


def test_the_wrong_gift_doesnt_start_it():
    body = FakeBody()
    errands, rcon, *_ = make(body=body)
    run(errands.start("BuilderAlex", "cobblestone", 10, "me"))
    assert run(errands.got_tool()) is None  # still no pickaxe
    assert body.requests == []


def test_logs_means_any_wood_and_specific_woods_by_name():
    book = GatherBook.load()
    logs = book.find("wood")
    assert logs.item == "logs" and logs.how == "tree" and "pale_oak_log" in logs.counts
    assert book.find("logs") is logs and book.find("trees") is logs
    assert book.find("oak logs").item == "oak_log" and book.find("oak logs").counts == ("oak_log",)
    assert book.find("dark oak wood").item == "dark_oak_log"
    assert book.find("mangrove") is None  # roots tangle: left out


def test_any_wood_counts_every_kind_and_hands_them_all_over():
    body = FakeBody()
    errands, rcon, clock, moves, given = make({"data get entity Steve Inventory": LOGS}, body=body)
    run(errands.start("BuilderAlex", "logs", 14, "me"))
    assert body.requests[0][1]["how"] == "tree" and "birch_log" in body.requests[0][1]["items"]
    events = run(errands.on_body({"type": "errand_done", "reason": "done", "item": "logs", "got": 14, "want": 14,
                                  "trees": 2, "planted": 1, "unplanted": 1}))
    assert given == [("BuilderAlex", "oak_log"), ("BuilderAlex", "birch_log")]  # not the kinds he isn't carrying
    message = events[0].message
    assert "2 whole trees" in message and "no tops are left floating" in message
    assert "planted 1 sapling" in message and "no sapling to plant for 1" in message


def test_tree_logs_go_in_the_chest_together():
    body = FakeBody({"deposit": {"ok": True, "message": "put 9 oak log, 5 birch log in the storage chest"}})
    errands, *_ = make({"data get entity Steve Inventory": LOGS}, body=body, storage=(1, 64, 2))
    run(errands.start("BuilderAlex", "logs", 14, "chest"))
    run(errands.on_body({"type": "errand_done", "reason": "done", "item": "logs", "got": 14, "want": 14, "trees": 2}))
    deposit = next(p for c, p in body.requests if c == "deposit")
    assert "oak_log" in deposit["items"] and "birch_log" in deposit["items"]
