import asyncio

import pytest

from brain.errands import ERRAND_MAX_S, MINE_MAX_S, ErrandStore, Errands, GatherBook, Request
from brain.game import Game
from brain.knowledge import Knowledge
from brain.tools import Toolbox


class FakeRcon:
    def __init__(self, answers: dict[str, str]):
        self.answers, self.sent = answers, []

    async def command(self, command: str) -> str:
        self.sent.append(command)
        return self.answers.get(command, "")


NO_TABLE = {"ok": False, "reason": "no_table", "message": "there is no crafting table nearby"}


class FakeBody:
    def __init__(self, results=None):
        self.requests, self.results = [], {"craft": NO_TABLE, **(results or {})}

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
                      call=lambda n: {"BuilderAlex": "Alex"}.get(n, n), clock=clock, today=lambda: "2026-12-09")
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


def test_a_second_errand_joins_the_queue():
    errands, *_ = make(body=FakeBody())
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    result = run(errands.start("BuilderAlex", "dirt", 5, "me"))
    assert result["ok"] and "number 1 in his queue" in result["message"] and "not now" in result["message"]
    assert [b for b, _ in errands._body.requests].count("gather") == 1  # only the first one set off
    assert "then" not in errands.status()["message"] and "5 dirt for Alex" in errands.status()["message"]


def test_steve_asks_for_a_pickaxe_before_digging_stone():
    body = FakeBody()
    errands, *_ = make(body=body)
    result = run(errands.start("BuilderAlex", "cobblestone", 10, "me"))
    assert not result["ok"] and "pickaxe" in result["message"]
    assert "gather" not in [c for c, _ in body.requests]  # he tried to make one, but there's no table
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
    body = FakeBody({"deposit": [{"ok": False, "message": "couldn't walk there", "reason": "far"},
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
    assert given == [] and "found none because there's none left on the surface" in events[0].message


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
    assert "gather" not in [c for c, _ in body.requests]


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


def test_blocks_gathered_for_a_build_are_kept_to_build_with():
    errands, rcon, clock, moves, given = make()
    assert run(errands.start("BuilderAlex", "sand", 5, "build"))["ok"]
    [done] = run(errands.on_body(DONE_SAND))
    assert given == [] and "keeps them to build with" in done.message


def test_the_end_of_a_gather_for_a_build_goes_to_the_build():
    errands, rcon, clock, moves, given = make()
    told = []

    async def gathered(player, summary, called_back):
        told.append((player, summary, called_back))
        return []

    errands.build_with(gathered)
    assert run(errands.start("BuilderAlex", "sand", 8, "build"))["ok"]
    run(errands.on_body({"type": "errand_done", "reason": "none_left", "item": "sand", "got": 0, "want": 8}))
    assert told and told[0][0] == "BuilderAlex" and told[0][1].startswith("found none because")
    assert told[0][2] is False and given == []


def test_called_back_from_a_gather_for_a_build_he_keeps_the_blocks():
    """Playtest: "come here" mid-gather handed over the wall's 21 cobblestone with the 4 he'd gathered."""
    errands, rcon, clock, moves, given = make()
    told = []

    async def gathered(player, summary, called_back):
        told.append(called_back)
        return []

    errands.build_with(gathered)
    run(errands.start("BuilderAlex", "sand", 8, "build"))
    run(errands.recall("BuilderAlex"))  # "come here"
    run(errands.on_body({"type": "errand_done", "reason": "stopped", "item": "sand", "got": 4, "want": 8}))
    assert told == [True] and given == []


def test_tree_logs_go_in_the_chest_together():
    body = FakeBody({"deposit": {"ok": True, "message": "put 9 oak log, 5 birch log in the storage chest"}})
    errands, *_ = make({"data get entity Steve Inventory": LOGS}, body=body, storage=(1, 64, 2))
    run(errands.start("BuilderAlex", "logs", 14, "chest"))
    run(errands.on_body({"type": "errand_done", "reason": "done", "item": "logs", "got": 14, "want": 14, "trees": 2}))
    deposit = next(p for c, p in body.requests if c == "deposit")
    assert "oak_log" in deposit["items"] and "birch_log" in deposit["items"]


DONE_SAND = {"type": "errand_done", "reason": "done", "got": 5, "item": "sand"}


def test_the_next_errand_starts_when_the_last_is_handed_over():
    body = FakeBody()
    errands, *_ = make(body=body)
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "dirt", 7, "me"))
    run(errands.on_body(DONE_SAND))
    events = run(errands.tick())
    assert len(events) == 1 and "7 dirt" in events[0].message
    gathers = [p for c, p in body.requests if c == "gather"]
    assert [g["item"] for g in gathers] == ["sand", "dirt"] and gathers[1]["count"] == 7
    assert errands.current.what.item == "dirt" and not errands._store.queue()


def test_nothing_starts_while_he_is_handing_over():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "dirt", 7, "me"))
    errands.current, errands._finishing = None, True
    assert run(errands.tick()) == [] and len(errands._store.queue()) == 1


def test_called_back_the_queue_waits_until_carry_on():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "dirt", 7, "me"))
    run(errands.recall("BuilderAlex"))
    run(errands.on_body({**DONE_SAND, "reason": "stopped"}))
    assert run(errands.tick()) == [] and "paused" in errands.status()["message"]
    assert "7 dirt" in errands.carry_on()["message"]
    assert len(run(errands.tick())) == 1 and errands.current.what.item == "dirt"


def test_forget_clears_the_queue_but_not_the_errand_hes_on():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "dirt", 7, "me"))
    run(errands.start("BuilderAlex", "gravel", 3, "me"))
    assert "2 errands" in errands.forget()["message"]
    assert errands.current.what.item == "sand" and not errands._store.queue()


def test_the_queue_is_kept_between_restarts(tmp_path):
    store = ErrandStore(tmp_path / "e.sqlite")
    store.enqueue(Request("BuilderAlex", "sand", 5))
    store.paused = True
    again = ErrandStore(tmp_path / "e.sqlite")
    assert [(q.request.item, q.request.count) for q in again.queue()] == [("sand", 5)] and again.paused


def test_the_queue_has_a_limit():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "sand", 1, "me"))
    for _ in range(8):
        assert run(errands.start("BuilderAlex", "dirt", 1, "me"))["ok"]
    assert "8 errands waiting" in run(errands.start("BuilderAlex", "dirt", 1, "me"))["message"]


def test_a_queued_errand_whose_player_left_is_dropped():
    errands, rcon, *_ = make()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "dirt", 7, "me"))
    run(errands.on_body(DONE_SAND))
    rcon.answers["list"] = "There are 1 of a max of 20 players online: Steve"
    assert run(errands.tick()) == [] and errands.current is None and not errands._store.queue()


def test_a_queued_errand_without_its_tool_is_dropped_with_a_reason():
    errands, rcon, *_ = make(answers={"data get entity Steve Inventory": PICKAXE})
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    run(errands.on_body(DONE_SAND))
    rcon.answers["data get entity Steve Inventory"] = NOTHING  # the pickaxe broke
    events = run(errands.tick())
    assert len(events) == 1 and "needs a pickaxe" in events[0].message and errands.current is None


def test_queued_while_busy_without_its_tool_he_says_he_will_need_one():
    errands, rcon, *_ = make(answers={"data get entity Steve Inventory": NOTHING})
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    result = run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    assert result["ok"] and "need a pickaxe" in result["message"] and "crafting table" in result["message"]


# ---- daily limits ----

def test_each_rarity_has_its_own_daily_limit():
    book = GatherBook.load()
    assert book.find("sand").daily_limit == 256 and book.find("clay").daily_limit == 64


def test_the_limit_shrinks_with_what_he_gathers_and_has_promised():
    errands, *_ = make()
    clay = errands._book.find("clay")
    assert errands.left_today(clay) == 64
    result = run(errands.start("BuilderAlex", "clay", 40, "me"))
    assert "24 more clay ball today" in result["message"]
    run(errands.on_body({"type": "errand_done", "reason": "done", "got": 40}))
    assert errands.left_today(clay) == 24 and errands._store.gathered("2026-12-09", "clay_ball") == 40


def test_asking_for_more_than_is_left_gets_what_is_left():
    errands, *_ = make()
    errands._store.add_gathered("2026-12-09", "clay_ball", 60)
    result = run(errands.start("BuilderAlex", "clay", 20, "me"))
    assert result["ok"] and errands.current.count == 4 and "Only 4, because" in result["message"]


def test_none_left_today_means_no():
    errands, *_ = make()
    errands._store.add_gathered("2026-12-09", "clay_ball", 64)
    result = run(errands.start("BuilderAlex", "clay", 5, "me"))
    assert not result["ok"] and "sun comes up" in result["message"] and errands.current is None


def test_a_new_day_starts_afresh():
    errands, *_ = make()
    errands._store.add_gathered("2026-12-08", "clay_ball", 64)
    assert errands.left_today(errands._book.find("clay")) == 64


def test_queued_errands_count_against_the_limit():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "clay", 30, "me"))
    run(errands.start("BuilderAlex", "clay", 30, "me"))
    assert errands.left_today(errands._book.find("clay")) == 4


def test_all_wood_shares_one_limit():
    errands, *_ = make()
    errands._store.add_gathered("2026-12-09", "logs", 250)
    assert errands.left_today(errands._book.find("oak logs")) == 6
    assert errands.left_today(errands._book.find("wood")) == 6


def test_when_one_ends_he_says_what_is_still_queued():
    errands, *_ = make()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "dirt", 7, "me"))
    run(errands.recall("BuilderAlex"))
    events = run(errands.on_body({**DONE_SAND, "reason": "stopped"}))
    assert "Still in his queue: 7 dirt for Alex" in events[0].message and "carry on" in events[0].message


def test_whats_next_without_an_adventure_tells_the_errand_queue():
    errands, rcon, *_ = make()
    run(errands.start("BuilderAlex", "sand", 5, "me"))
    run(errands.start("BuilderAlex", "dirt", 7, "me"))

    class NoAdventure:
        async def status(self, player):
            return {"ok": False, "message": "no adventure"}

    toolbox = Toolbox(FakeBody(), Game(rcon, "Steve"), Knowledge.load(), errands=errands)
    toolbox._adventures = NoAdventure()
    result = run(toolbox.run("adventure_status", {}, "BuilderAlex"))
    assert "7 dirt for Alex" in result["message"]


# ---- making the tool ----

MADE = {"ok": True, "item": "wooden_pickaxe", "message": "made a wooden pickaxe at the crafting table",
        "table": {"x": 5, "y": 64, "z": 5}}
MISSING = {"ok": False, "reason": "missing", "message": "hasn't got the materials", "table": {"x": 5, "y": 64, "z": 5}}


def test_with_a_table_and_wood_he_makes_the_pickaxe_and_sets_off():
    body = FakeBody({"craft": MADE})
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    result = run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    assert result["ok"] and result["message"].startswith("Steve made a wooden pickaxe")
    craft = [p for c, p in body.requests if c == "craft"][0]
    assert craft["items"] == ["stone_pickaxe", "wooden_pickaxe"]  # the best he can make first
    assert errands.current.what.item == "cobblestone"


def test_without_wood_he_chops_some_first_then_makes_it_then_does_the_errand():
    body = FakeBody({"craft": [MISSING, MADE]})
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    result = run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    assert result["ok"] and "chop 3 logs" in result["message"] and "5 cobblestone" in result["message"]
    assert errands.current.what.item == "logs" and errands.current.then == Request("BuilderAlex", "cobblestone", 5)
    events = run(errands.on_body({"type": "errand_done", "reason": "done", "got": 3}))
    crafts = [p for c, p in body.requests if c == "craft"]
    assert crafts[1]["x"] == 5  # the same table again
    assert errands.current.what.item == "cobblestone" and "made a wooden pickaxe" in events[0].message


def test_wood_for_a_tool_is_kept_not_handed_over():
    body = FakeBody({"craft": [MISSING, MADE]})
    errands, rcon, clock, moves, given = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    run(errands.on_body({"type": "errand_done", "reason": "done", "got": 3}))
    assert given == [] and moves == []


def test_called_back_from_chopping_the_errand_waits_in_the_queue():
    body = FakeBody({"craft": MISSING})
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    run(errands.recall("BuilderAlex"))
    events = run(errands.on_body({"type": "errand_done", "reason": "stopped", "got": 1}))
    assert "waits in his queue" in events[0].message
    assert [(q.request.item, q.request.count) for q in errands._store.queue()] == [("cobblestone", 5)]


def test_if_he_still_cant_make_it_he_asks_and_a_gift_starts_it():
    body = FakeBody({"craft": [MISSING, MISSING]})
    errands, rcon, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    events = run(errands.on_body({"type": "errand_done", "reason": "done", "got": 3}))
    assert "couldn't make one" in events[0].message and errands.current is None
    rcon.answers["data get entity Steve Inventory"] = PICKAXE
    assert run(errands.got_tool())["ok"] and errands.current.what.item == "cobblestone"


def test_no_table_means_he_asks_for_the_tool_or_a_table():
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING})
    result = run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    assert not result["ok"] and "no crafting table" in result["message"] and errands.current is None


def test_he_doesnt_craft_when_he_has_the_tool():
    body = FakeBody()
    errands, *_ = make(answers={"data get entity Steve Inventory": PICKAXE}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    assert "craft" not in [c for c, _ in body.requests]


def test_none_found_says_where_he_looks_so_players_know_where_to_take_him():
    errands, *_ = make({"data get entity Steve Inventory": PICKAXE})
    run(errands.start("BuilderAlex", "cobblestone", 10, "me"))
    events = run(errands.on_body({"type": "errand_done", "reason": "none_left", "got": 0}))
    assert "found none because there's no bare cliff" in events[0].message


def test_a_new_errand_looks_for_the_nearest_table_not_the_last_one():
    body = FakeBody({"craft": [MADE, MADE]})
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    run(errands.on_body({"type": "errand_done", "reason": "done", "got": 5}))
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    crafts = [p for c, p in body.requests if c == "craft"]
    assert len(crafts) == 2 and "x" not in crafts[1]


def test_back_from_chopping_a_gone_table_means_the_nearest_one():
    gone = {"ok": False, "reason": "no_table", "message": "the crafting table is gone"}
    body = FakeBody({"craft": [MISSING, gone, MADE]})
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    run(errands.on_body({"type": "errand_done", "reason": "done", "got": 3}))
    crafts = [p for c, p in body.requests if c == "craft"]
    assert crafts[1]["x"] == 5 and "x" not in crafts[2]
    assert errands.current.what.item == "cobblestone"


# ---- fixes from the review of PR #6 ----

def test_called_back_from_chopping_he_doesnt_go_straight_back_out():
    body = FakeBody({"craft": MISSING})
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))  # nothing else queued
    run(errands.recall("BuilderAlex"))
    run(errands.on_body({"type": "errand_done", "reason": "stopped", "got": 1}))
    assert run(errands.tick()) == [] and errands.current is None
    assert "carry on" in errands.status()["message"]


def test_chopping_that_takes_too_long_isnt_started_again():
    body = FakeBody({"craft": MISSING})
    errands, rcon, clock, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    run(errands.start("BuilderAlex", "cobblestone", 5, "me"))
    clock.now += ERRAND_MAX_S + 1
    run(errands.tick())
    events = run(errands.on_body({"type": "errand_done", "reason": "stopped", "got": 1}))
    assert "taking too long" in events[0].message
    assert run(errands.tick()) == [] and errands.current is None and not errands._store.queue()


def test_the_errand_waiting_on_a_tool_keeps_its_place_in_the_limit():
    body = FakeBody({"craft": MISSING})
    errands, *_ = make(answers={"data get entity Steve Inventory": NOTHING}, body=body)
    errands._store.add_gathered("2026-12-09", "cobblestone", 200)
    run(errands.start("BuilderAlex", "cobblestone", 50, "me"))  # off chopping wood first
    assert errands.left_today(errands._book.find("cobblestone")) == 6


def test_a_chest_that_fills_up_part_way_means_the_rest_goes_to_the_player():
    body = FakeBody({"deposit": {"ok": True, "message": "put 10 sand in the storage chest; it's full, so Steve still "
                                                        "has 6 sand", "stored": {"sand": 10}, "left": {"sand": 6}}})
    errands, rcon, clock, moves, given = make(body=body, storage=(1, 64, 1))
    run(errands.start("BuilderAlex", "sand", 16, "chest"))
    events = run(errands.on_body({"type": "errand_done", "reason": "done", "got": 16}))
    assert given == [("BuilderAlex", "sand")] and "still has 6 sand" in events[0].message


def test_asking_for_more_than_a_stack_says_so():
    errands, *_ = make()
    result = run(errands.start("BuilderAlex", "sand", 100, "me"))
    assert errands.current.count == 64 and "One stack (64) per errand" in result["message"]


STONE_PICK_TORCHES = ('Steve has the following entity data: [{count: 1, Slot: 0b, id: "minecraft:stone_pickaxe"}, '
                      '{count: 12, Slot: 1b, id: "minecraft:torch"}]')
STONE_PICK = 'Steve has the following entity data: [{count: 1, Slot: 0b, id: "minecraft:stone_pickaxe"}]'


def test_ore_comes_from_caves_by_its_everyday_name():
    book = GatherBook.load()
    assert book.find("iron").item == "raw_iron" and book.find("iron").how == "cave"
    assert book.find("coal").tier == "wooden" and book.find("gold").tier == "iron"
    assert "deepslate_iron_ore" in book.find("iron ore").blocks


def test_caves_need_torches_and_a_gift_of_them_starts_it():
    body = FakeBody()
    errands, rcon, *_ = make({"data get entity Steve Inventory": STONE_PICK}, body=body)
    result = run(errands.start("BuilderAlex", "iron", 5, "me"))
    assert not result["ok"] and "torches" in result["message"] and "Alex" in result["message"]
    rcon.answers["data get entity Steve Inventory"] = STONE_PICK_TORCHES
    assert run(errands.got_tool())["ok"]
    cmd, params = body.requests[-1]
    assert cmd == "gather" and params["how"] == "cave" and "iron_ore" in params["blocks"]


def test_he_wont_chop_wood_for_a_stone_pickaxe():
    body = FakeBody({"craft": {"ok": False, "reason": "missing", "message": "not enough cobblestone"}})
    errands, *_ = make({"data get entity Steve Inventory": PICKAXE.replace("wooden_pickaxe", "torch").replace(
        "count: 1", "count: 12")}, body=body)
    result = run(errands.start("BuilderAlex", "iron", 5, "me"))
    assert not result["ok"] and "pickaxe" in result["message"]
    assert "gather" not in [c for c, _ in body.requests]


def test_out_of_torches_he_goes_back_for_the_rest_once_some_are_dropped():
    body = FakeBody()
    errands, rcon, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    kept = []
    errands.connect(errands._come_to, errands._give_back, keep=kept.extend)
    assert run(errands.start("BuilderAlex", "iron", 5, "me"))["ok"]
    rcon.answers["data get entity Steve Inventory"] = STONE_PICK
    done = run(errands.on_body({"type": "errand_done", "reason": "dark", "item": "raw_iron", "got": 3, "want": 5}))
    assert "torches" in done[-1].message and "other 2" in done[-1].message
    assert run(errands.tick()) == []  # still none: nothing happens
    rcon.answers["data get entity Steve Inventory"] = STONE_PICK_TORCHES  # dropped at his feet, no word said
    [resumed] = run(errands.tick())
    assert resumed.player == "BuilderAlex" and errands.busy
    cmd, params = body.requests[-1]
    assert cmd == "gather" and params["count"] == 2 and params["how"] == "cave"
    assert "torch" in kept and "stone_pickaxe" in kept


def test_told_to_stay_while_he_waits_for_torches_he_stays_until_carry_on():
    body = FakeBody()
    errands, rcon, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    errands.connect(errands._come_to, errands._give_back, keep=lambda items: None)
    run(errands.start("BuilderAlex", "iron", 5, "me"))
    rcon.answers["data get entity Steve Inventory"] = STONE_PICK
    run(errands.on_body({"type": "errand_done", "reason": "dark", "item": "raw_iron", "got": 3, "want": 5}))
    errands.halt()  # "Steve, stay here"
    rcon.answers["data get entity Steve Inventory"] = STONE_PICK_TORCHES
    assert run(errands.tick()) == [] and not errands.busy
    assert "once he has what it needs" in errands.carry_on()["message"]
    [resumed] = run(errands.tick())
    assert resumed.player == "BuilderAlex" and errands.busy


DIRT = 'Steve has the following entity data: [{count: %d, Slot: 0b, id: "minecraft:dirt"}]'


def test_only_tall_trees_left_he_asks_for_dirt_to_climb_and_goes_back_with_it():
    body = FakeBody()
    errands, rcon, *_ = make({"data get entity Steve Inventory": NOTHING}, body=body)
    kept = []
    errands.connect(errands._come_to, errands._give_back, keep=kept.extend)
    assert run(errands.start("BuilderAlex", "logs", 16, "me"))["ok"]
    [done] = run(errands.on_body({"type": "errand_done", "reason": "none_left", "item": "oak_log", "got": 0,
                                  "want": 16, "climb_need": 22}))
    assert "22 blocks" in done.message and "dirt, stone, gravel" in done.message and "too tall" in done.message
    rcon.answers["data get entity Steve Inventory"] = DIRT % 10
    assert run(errands.tick()) == [], "not enough to climb on"
    rcon.answers["data get entity Steve Inventory"] = DIRT % 30  # dropped at his feet
    [resumed] = run(errands.tick())
    assert resumed.player == "BuilderAlex" and errands.busy
    cmd, params = body.requests[-1]
    assert cmd == "gather" and params["count"] == 16 and params["how"] == "tree"
    assert "dirt" in kept


def test_a_body_restart_ends_the_errand_and_the_queue_goes_on():
    body = FakeBody()
    errands, *_ = make(body=body)
    assert run(errands.start("BuilderAlex", "sand", 20, "me"))["ok"]
    assert "queue" in run(errands.start("BuilderAlex", "sand", 5, "me"))["message"]
    errands.lost()
    assert not errands.busy
    assert run(errands.tick()) == [], "not until the body is back in the world"
    errands.spawned()
    [started] = run(errands.tick())
    assert errands.busy and body.requests[-1][1]["count"] == 5


def test_busy_filling_a_crater_the_errand_waits_in_the_queue():
    busy = {"ok": False, "reason": "busy", "message": "already filling a creeper crater"}
    body = FakeBody({"gather": [busy, busy, {"ok": True, "message": "off"}, {"ok": True, "message": "off"}]})
    errands, _, clock, *_ = make(body=body)
    result = run(errands.start("BuilderAlex", "sand", 8, "me"))
    assert result["ok"] and "filling a creeper crater first" in result["message"] and "queue" in result["message"]
    assert not errands.busy
    assert run(errands.tick()) == [], "not straight away"
    clock.now += 11
    assert run(errands.tick()) == [], "still busy: nothing said, still queued"
    assert [q.request.count for q in errands._store.queue()] == [8]
    run(errands.start("BuilderAlex", "sand", 3, "me"))  # another while it waits: behind it
    assert [q.request.count for q in errands._store.queue()] == [8, 3]
    clock.now += 11
    [started] = run(errands.tick())
    assert errands.busy and "next errand" in started.message


def test_a_mine_sends_the_body_down_to_the_level_for_that_ore():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    result = run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))
    assert result["ok"] and "staircase down to y 16" in result["message"]
    cmd, params = body.requests[-1]
    assert cmd == "mine" and params["y"] == 16 and params["item"] == "raw_iron" and params["username"] == "BuilderAlex"


def test_only_ore_gets_a_mine():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    result = run(errands.start("BuilderAlex", "sand", 5, "me", mine=True))
    assert not result["ok"] and "only digs a mine for ore" in result["message"]
    assert "mine" not in [c for c, _ in body.requests]


def test_a_mine_needs_torches():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK}, body=body)
    result = run(errands.start("BuilderAlex", "coal", 5, "me", mine=True))
    assert not result["ok"] and "in his mine" in result["message"]


def test_the_end_of_a_mine_says_how_deep_he_got_and_why_he_stopped():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "water", "item": "raw_iron",
                                "got": 0, "want": 5, "depth": 41, "steps": 23}))
    assert "23 steps down to y 41" in done[-1].message and "water" in done[-1].message
    assert "short of y 16" in done[-1].message and "why he stopped" in done[-1].message
    assert "tunnels" not in done[-1].message


def test_an_old_queue_gets_the_mine_column(tmp_path):
    import sqlite3
    db = sqlite3.connect(str(tmp_path / "e.sqlite"))
    db.execute("CREATE TABLE queue (id INTEGER PRIMARY KEY, player TEXT NOT NULL, item TEXT NOT NULL, "
               "count INTEGER NOT NULL, deliver TEXT NOT NULL, added REAL NOT NULL)")
    db.execute("INSERT INTO queue (player, item, count, deliver, added) VALUES ('BuilderAlex', 'sand', 5, 'me', 0)")
    db.commit()
    db.close()
    store = ErrandStore(tmp_path / "e.sqlite")
    assert store.queue()[0].request == Request("BuilderAlex", "sand", 5, "me")
    store.enqueue(Request("BuilderAlex", "raw_iron", 5, "me", mine=True))
    assert ErrandStore(tmp_path / "e.sqlite").queue()[1].request.mine


def test_a_queued_mine_stays_a_mine():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "sand", 5, "me"))["ok"]
    assert run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))["ok"]
    assert errands._store.queue()[0].request.mine


def test_a_mine_that_found_its_ore_in_the_tunnel_hands_over_the_other_ore_too():
    body = FakeBody()
    errands, rcon, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    given = []

    async def give_back(player, item=None):
        given.append(item)
        return {"ok": True, "message": f"gave {item}"}

    async def come_to(player):
        return None

    errands.connect(come_to, give_back)
    errands._near = lambda player: asyncio.sleep(0, True)
    assert run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))["ok"]
    rcon.answers["data get entity Steve Inventory"] = (
        '[{Slot: 0b, id: "minecraft:raw_iron", count: 5}, {Slot: 1b, id: "minecraft:raw_copper", count: 7}]')
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "done", "item": "raw_iron", "got": 5,
                                "want": 5, "depth": 16, "steps": 50, "tunnel": 12, "sealed": 2,
                                "found": {"raw_iron": 5, "raw_copper": 7}}))
    message = done[-1].message
    assert "tunnel 12 blocks long" in message and "all 5 raw iron" in message and "7 raw copper" in message
    assert "sealing 2 openings" in message
    assert given == ["raw_iron", "raw_copper"]
    copper = errands._book.find("copper")
    assert errands.left_today(copper) == copper.daily_limit - 7  # counts against copper's own limit


def test_the_limit_note_says_after_this():
    errands, *_ = make()
    sand = errands._book.find("sand")
    assert "After this he can gather" in errands._limit_note(sand, 5, 10, False)
    assert "That's all the" in errands._limit_note(sand, 5, 0, False)


def test_a_mine_stopped_when_he_was_hurt_waits_for_carry_on():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "coal", 16, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "hurt", "item": "coal", "got": 5,
                                "want": 16, "depth": 56, "steps": 16}))
    assert "carry on" in done[-1].message
    waiting = errands._store.queue()
    assert len(waiting) == 1 and waiting[0].request.mine and waiting[0].request.count == 11
    assert errands._store.paused
    assert "carries on" in errands.carry_on()["message"]


def test_out_of_chests_for_his_mine_room_he_asks_for_two_and_waits():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "coal", 16, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "no_chest", "item": "coal", "got": 3,
                                "want": 16, "depth": 50, "steps": 22}))
    assert "two chests" in done[-1].message
    assert len(errands._store.queue()) == 1


def test_the_end_of_a_mine_says_what_he_stored_in_his_mine_room():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "coal", 16, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "done", "item": "coal", "got": 16,
                                "want": 16, "depth": 40, "steps": 30, "room": "built",
                                "stored": {"cobblestone": 300, "dirt": 20}}))
    assert "dug a room" in done[-1].message and "320 blocks" in done[-1].message


def test_a_mine_into_the_spawn_area_says_so_and_he_says_if_he_is_still_down_there():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "spawn", "item": "raw_iron",
                                "got": 0, "want": 5, "depth": 26, "steps": 33, "out": False}))
    assert "spawn area" in done[-1].message and "still down in his mine" in done[-1].message
    assert "came back up" not in done[-1].message


def test_with_nothing_to_hand_over_he_still_comes_back_to_them():
    errands, rcon, clock, moves, given = make({"data get entity Steve Inventory": STONE_PICK_TORCHES,
                                               "list": "There are 1 of a max of 20 players online: BuilderAlex"})
    assert run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "tunnel_end", "item": "raw_iron",
                                "got": 0, "want": 5, "depth": 16, "tunnel": 32, "walked": 54, "out": True}))
    assert moves == ["BuilderAlex"] and "on his way back to Alex" in done[-1].message


def test_the_end_of_a_mine_counts_his_side_tunnels():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "tunnel_end", "item": "raw_iron",
                                "got": 2, "want": 5, "depth": 16, "tunnel": 12, "walked": 60, "branches": 8}))
    assert "8 side tunnels" in done[-1].message and "next time" in done[-1].message


def test_out_of_pickaxes_in_his_mine_he_makes_sure_to_ask_for_one():
    body = FakeBody()
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "coal", 16, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "need_tool", "item": "coal",
                                "got": 0, "want": 16, "depth": 40, "tunnel": 15, "walked": 44,
                                "found": {"raw_copper": 39}, "stored": {"cobblestone": 177}}))
    assert done[-1].message.endswith("Be sure to say he needs a pickaxe to carry on.")


def test_a_new_mine_here_is_kept_in_the_queue_as_one():
    store = ErrandStore(":memory:")
    store.enqueue(Request("BuilderAlex", "coal", 5, "me", mine=True, here=True))
    store.enqueue(Request("BuilderAlex", "coal", 5, "me", mine=True))
    assert [(q.request.mine, q.request.here) for q in store.queue()] == [(True, True), (True, False)]


def test_going_back_to_his_old_mine():
    body = FakeBody({"mine": {"ok": True, "old": True, "message": "off back to his mine at -165, -748"}})
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    result = run(errands.start("BuilderAlex", "coal", 5, "me", mine=True))
    assert result["ok"] and "back to his own mine" in result["message"]
    assert body.requests[-1][1]["here"] is False


def test_the_daily_limits_count_minecraft_days_from_the_body():
    class DayBody(FakeBody):
        day = 134

        async def request(self, cmd, timeout=5.0, **params):
            if cmd == "world":
                return {"ok": True, "day": self.day}
            return await super().request(cmd, timeout, **params)

    body = DayBody()
    store = ErrandStore(":memory:")
    errands = Errands(GatherBook.load(), store, body, Game(FakeRcon({"data get entity Steve Inventory": STONE_PICK_TORCHES}), "Steve"))
    store.add_gathered("minecraft-day-134", "raw_iron", 16)
    refused = run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))
    assert not refused["ok"] and "sun comes up" in refused["message"]
    body.day = 135  # the sun came up
    assert run(errands.start("BuilderAlex", "iron", 5, "me", mine=True))["ok"]


def test_a_mine_gets_longer_before_he_is_called_back_and_then_waits_for_carry_on():
    body = FakeBody()
    errands, rcon, clock, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES}, body=body)
    assert run(errands.start("BuilderAlex", "iron", 16, "me", mine=True))["ok"]
    clock.now += ERRAND_MAX_S + 1
    run(errands.tick())
    assert ("stop_work", {}) not in body.requests  # 10 minutes is too short for a mine
    clock.now += MINE_MAX_S
    run(errands.tick())
    assert body.requests[-1] == ("stop_work", {})
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "stopped", "item": "raw_iron",
                                "got": 14, "want": 16, "depth": 16, "tunnel": 115, "walked": 169, "branches": 7}))
    assert "too long" in done[-1].message and "carry on" in done[-1].message
    assert errands._store.queue()[0].request.count == 2


def test_asking_again_for_a_stopped_mine_takes_it_over_instead_of_hitting_the_limit():
    # Playtest: a redstone mine stopped for chests with none found; its 16 waited in the queue,
    # and every new 'mine for redstone' was refused as over the 16-a-day limit.
    iron_pick = STONE_PICK_TORCHES.replace("stone_pickaxe", "iron_pickaxe")
    errands, *_ = make({"data get entity Steve Inventory": iron_pick})
    errands._store.enqueue(Request("BuilderAlex", "redstone", 16, "me", mine=True, here=True))
    errands._store.paused = True
    result = run(errands.start("BuilderAlex", "redstone", 16, "me", mine=True))
    assert result["ok"], result["message"]
    assert errands.current.count == 16 and errands._store.queue() == []
    assert errands.left_today(errands._book.find("redstone")) == 0


def _paused_redstone_mine(count=16):
    iron_pick = STONE_PICK_TORCHES.replace("stone_pickaxe", "iron_pickaxe")
    errands, *_ = make({"data get entity Steve Inventory": iron_pick})
    errands._store.enqueue(Request("BuilderAlex", "redstone", count, "me", mine=True, here=True))
    errands._store.paused = True
    return errands


def test_taking_over_a_waiting_mine_keeps_to_what_is_left_of_today():
    # Review: 10 of the 16 gathered today, the paused mine's 16 taken over: 6, not 16.
    errands = _paused_redstone_mine()
    errands._store.add_gathered("2026-12-09", "redstone", 10)
    result = run(errands.start("BuilderAlex", "redstone", 16, "me", mine=True))
    assert result["ok"] and errands.current.count == 6 and errands._store.queue() == []


def test_asking_for_fewer_than_the_waiting_mine_leaves_the_rest_waiting():
    errands = _paused_redstone_mine()
    assert run(errands.start("BuilderAlex", "redstone", 4, "me", mine=True))["ok"]
    assert errands.current.count == 4
    assert [(q.request.item, q.request.count, q.request.mine) for q in errands._store.queue()] == [("redstone", 12, True)]


def test_only_the_same_thing_is_taken_over():
    errands, *_ = make()
    errands._store.enqueue(Request("BuilderAlex", "oak_log", 10, "me"))
    errands._store.paused = True
    assert run(errands.start("BuilderAlex", "birch log", 5, "me"))["ok"]
    assert [q.request.item for q in errands._store.queue()] == ["oak_log"]  # birch isn't the oak waiting


def test_the_day_only_goes_forward_whatever_the_time_is_set_to():
    store = ErrandStore(":memory:")
    assert store.next_day(134, 18000) == 134  # the first time: the game's own day
    assert store.next_day(134, 20000) == 134
    assert store.next_day(135, 100) == 135  # the sun came up
    assert store.next_day(0, 1000) == 136  # '/time set day' put the game's count back to 0
    assert store.next_day(0, 13000) == 136
    assert store.next_day(0, 1000) == 137  # set to morning again, still day 0 in the game
    assert store.next_day(0, 1500) == 137
    assert store.next_day(2, 500) == 139  # two nights slept through


def test_diamond_ore_he_cannot_take_is_left_for_a_player():
    errands, *_ = make({"data get entity Steve Inventory": STONE_PICK_TORCHES})
    assert run(errands.start("BuilderAlex", "iron", 16, "me", mine=True))["ok"]
    done = run(errands.on_body({"type": "errand_done", "mine": True, "reason": "treasure", "item": "raw_iron",
                                "got": 0, "want": 16, "depth": 16, "tunnel": 4, "walked": 0,
                                "block": "deepslate_diamond_ore", "found": {}}))
    said = done[-1].message
    assert "deepslate diamond ore" in said and "iron pickaxe or better" in said and "can't go any further" not in said
