import asyncio
import random

import pytest

from brain.adventures import Adventure, AdventureBook, AdventureMaster, AdventureStore, Step, validate_adventure
from brain.game import Found
from brain.quests import Challenge, QuestBook

SAM, ALEX = ".CraftySam", "BuilderAlex"
NAMES = {SAM: "Sam", ALEX: "Alex"}

LOGS = Challenge("logs", "long", "collect", "collect 16 logs", goal=16, suffix="_log", tip="Chop trees.")
ZOMBIES = Challenge("zombies", "long", "defeat", "defeat 3 zombies", goal=3, mob="zombie", tip="At night.")
VILLAGE = Challenge("village", "long", "structure", "find a village", target="village", tip="Plains.")
BED = Challenge("bed", "long", "collect", "craft a bed", suffix="_bed", tip="Wool and planks.")

CAMP = Adventure("camp", "Camp Out", "Let's camp!", "Great camp!",
                 (Step(LOGS, "Chop wood first!"), Step(ZOMBIES, "Zombies at the camp!"), Step(BED, "Make a bed!")))
TRIP = Adventure("trip", "The Trip", "Off we go!", "We made it!",
                 (Step(VILLAGE, "Find the village!"), Step(LOGS, "Chop wood!")))


class FakeGame:
    def __init__(self):
        self.players = {SAM, ALEX}
        self.inv = {SAM: {}, ALEX: {}}
        self.scores = {(SAM, "q_kill_zombie"): 10, (ALEX, "q_kill_zombie"): 4}
        self.pos = {SAM: (0.0, 64.0, 0.0), ALEX: (10.0, 64.0, 0.0)}
        self.dim = {SAM: "overworld", ALEX: "overworld"}
        self.structures = {"village": Found(300, 300, 424)}  # x, z, distance
        self.villagers = 6
        self.given = []

    async def online(self):
        return sorted(self.players) + ["Steve"]

    async def ensure_objective(self, name, criterion):
        pass

    async def score(self, p, objective):
        return self.scores.get((p, objective), 0)

    async def inventory(self, p):
        return self.inv.get(p, {})

    async def equipment(self, p):
        return {}

    async def dimension(self, p):
        return self.dim.get(p)

    async def position(self, p):
        return self.pos.get(p)

    async def locate_structure(self, p, s):
        return self.structures.get(s)

    async def locate_structure_from(self, x, z, s):
        return None

    async def count_villagers(self, x, z, enough):
        return self.villagers

    async def locate_biome(self, p, b):
        return None

    async def in_biome(self, p, b):
        return False

    async def give(self, p, item, count):
        if p not in self.players:
            return False
        self.given.append((p, item, count))
        return True


def make(adventures=(CAMP,), store=None, game=None):
    book = AdventureBook({a.key: a for a in adventures}, [("diamond", 2)])
    game = game or FakeGame()
    store = store or AdventureStore(":memory:")
    return AdventureMaster(book, store, game, call=lambda n: NAMES.get(n, n), rng=random.Random(1)), store, game


def run(coro):
    return asyncio.run(coro)


def test_real_adventures_load_and_survive_a_round_trip():
    book = AdventureBook.load(QuestBook.load().challenges)
    assert len(book.adventures) >= 5
    for adventure in book.adventures.values():
        assert Adventure.from_json(adventure.to_json()) == adventure


def test_validation():
    with pytest.raises(ValueError):
        validate_adventure(Adventure("x", "T", "i", "o", (Step(LOGS, "s" * 200), Step(BED, "ok"))))
    with pytest.raises(ValueError):
        validate_adventure(Adventure("x", "T", "i", "o", (Step(LOGS, "only one step"),)))
    with pytest.raises(ValueError):
        AdventureBook.load({})  # steps point at challenges that don't exist


def test_start_posts_the_story_and_first_step():
    master, _, _ = make()
    started = run(master.start(SAM))
    assert started["ok"]
    assert started["say"] == ["Adventure for Sam: Camp Out! Let's camp!",
                              "Step 1 of 3: Chop wood first! Goal: collect 16 logs. Tip: Chop trees."]
    again = run(master.start(SAM))
    assert again["ok"] is False and "already on the adventure 'Camp Out'" in again["message"]
    assert master.step_of(SAM) == LOGS


def test_one_member_holding_the_items_finishes_a_collect_step():
    master, _, game = make()
    run(master.start(SAM))
    run(master.invite(SAM, ALEX))
    game.inv[ALEX] = {"oak_log": 16}
    events = run(master.poll({SAM, ALEX}))
    assert [e.kind for e in events] == ["adventure"]
    assert events[0].say.split("\n") == ["Step 1 done: collect 16 logs!",
                                         "Step 2 of 3: Zombies at the camp! Goal: defeat 3 zombies. Tip: At night."]
    assert master.step_of(ALEX) == ZOMBIES


def test_party_kills_add_up_from_when_the_step_began():
    master, store, game = make()
    run(master.start(SAM))
    run(master.invite(SAM, ALEX))
    game.inv[SAM] = {"oak_log": 16}
    run(master.poll({SAM, ALEX}))  # on to the zombies: baselines 10 and 4
    game.scores[(SAM, "q_kill_zombie")] = 11
    events = run(master.poll({SAM, ALEX}))
    assert [e.kind for e in events] == ["progress"] and "1 of 3 done" in events[0].message
    game.scores[(ALEX, "q_kill_zombie")] = 6
    events = run(master.poll({SAM, ALEX}))
    assert "Step 2 done" in events[0].say


def test_finishing_rewards_everyone_and_holds_it_for_offline_members():
    master, store, game = make()
    run(master.start(SAM))
    run(master.invite(SAM, ALEX))
    game.inv[SAM] = {"oak_log": 16, "red_bed": 1}
    run(master.poll({SAM, ALEX}))  # logs
    game.scores[(SAM, "q_kill_zombie")] = 13
    run(master.poll({SAM, ALEX}))  # zombies
    game.players = {SAM}  # Alex logs off just before the end
    events = run(master.poll({SAM}))
    assert events[0].say.split("\n") == ["Adventure complete: Camp Out! Great camp!", "Reward for everyone: 2 diamond!"]
    assert game.given == [(SAM, "diamond", 2)]
    assert store.active_for(SAM) is None
    game.players = {SAM, ALEX}
    events = run(master.poll({SAM, ALEX}))
    assert game.given[-1] == (ALEX, "diamond", 2) and events[0].say == "Adventure reward for Alex: 2 diamond!"
    assert run(master.poll({SAM, ALEX})) == []  # handed over once


def test_one_rewarded_adventure_a_day():
    master, _, game = make()
    game.inv[SAM] = {"oak_log": 16, "red_bed": 1}
    game.scores[(SAM, "q_kill_zombie")] = 10
    for _ in range(2):
        run(master.start(SAM))
        run(master.poll({SAM}))
        game.scores[(SAM, "q_kill_zombie")] += 3
        run(master.poll({SAM}))
        last = run(master.poll({SAM}))
    assert "No reward left today" in last[0].say
    assert game.given == [(SAM, "diamond", 2)]


def test_invites():
    master, _, _ = make()
    assert run(master.invite(SAM, ALEX))["ok"] is False  # no adventure yet
    run(master.start(SAM))
    joined = run(master.invite(SAM, ALEX))
    assert joined["ok"] and joined["say"] == ["Alex joined the adventure: Camp Out! Now on step 1: collect 16 logs."]
    assert run(master.invite(SAM, ALEX))["ok"] is False
    assert run(master.invite(ALEX, SAM))["ok"] is False


def test_travel_step_gives_a_direction_and_far_ones_are_skipped():
    master, _, game = make([TRIP])
    started = run(master.start(SAM))
    assert "The village is about 424 blocks south-east of Sam" in started["say"][1]
    game.pos[SAM] = (290.0, 64.0, 290.0)
    events = run(master.poll({SAM}))
    assert "Step 1 done: find a village" in events[0].say

    master, _, game = make([TRIP])
    game.structures["village"] = Found(5000, 0, 5000)
    assert run(master.start(SAM))["ok"] is False  # the first step can't be set up here


def test_leaving():
    master, store, _ = make()
    run(master.start(SAM))
    run(master.invite(SAM, ALEX))
    assert "Alex can carry on" in run(master.leave(SAM))["message"]
    assert store.active_for(ALEX)["leader"] == ALEX
    assert "over for now" in run(master.leave(ALEX))["message"]
    assert store.active_for(ALEX) is None


def test_carries_on_after_a_restart(tmp_path):
    db = tmp_path / "quests.sqlite"
    master, _, game = make(store=AdventureStore(db))
    run(master.start(SAM))
    master2, _, _ = make(adventures=(), store=AdventureStore(db), game=game)  # even if the file changed
    game.inv[SAM] = {"oak_log": 16}
    events = run(master2.poll({SAM}))
    assert "Step 2 of 3" in events[0].say


def test_tools_fall_back_to_the_adventure_and_check_invitees():
    from brain.knowledge import Knowledge
    from brain.quests import QuestBook, QuestMaster, QuestStore
    from brain.tools import Toolbox

    class Body:
        def __init__(self):
            self.requests = []

        async def request(self, cmd, **params):
            self.requests.append(cmd)
            return {"ok": True, "message": "done"}

    master, _, game = make()

    async def check_player(name):
        return next((p for p in game.players if p.lower() == name.lower()), None)
    game.check_player = check_player
    quests = QuestMaster(QuestBook({}, {"quick": [], "long": []}, 3, []), QuestStore(":memory:"), game)
    body = Body()
    box = Toolbox(body, game, Knowledge.load(), quests=quests, adventures=master)
    assert run(box.run("start_adventure", {}, SAM))["ok"] and body.requests == ["follow"]
    status = run(box.run("check_challenge", {}, SAM))  # "how many more logs?" with no challenge, mid-adventure
    assert status["ok"] and "progress 0 of 16" in status["message"]
    assert run(box.run("invite_to_adventure", {"player": "Notch"}, SAM))["ok"] is False
    assert run(box.run("invite_to_adventure", {"player": "builderalex"}, SAM))["ok"]


GOOD_REMIX = {"title": "The Cosy Cabin", "intro": "Let’s build a cabin — a cosy one! \U0001F3E1",
              "outro": "What a cabin! Time for a nap.",
              "steps": [{"challenge": "logs", "story": "Chop some wood for the walls."},
                        {"challenge": "zombies", "story": "Shoo the zombies away from the cabin!"},
                        {"challenge": "bed", "story": "Make a comfy bed."}]}


def remix_book():
    from dataclasses import replace
    challenges = {c.key: c for c in (replace(LOGS, size="quick"), replace(ZOMBIES, size="quick"), VILLAGE,
                                     replace(BED, size="quick"))}
    return AdventureBook({"camp": CAMP}, [("diamond", 2)], challenges)


def test_remix_is_cleaned_and_checked():
    from brain.adventures import clean_text, remix_from
    adventure = remix_from(GOOD_REMIX, remix_book().challenges, "remix_1")
    assert adventure.intro == "Let's build a cabin - a cosy one!"
    assert [s.challenge.key for s in adventure.steps] == ["logs", "zombies", "bed"]
    assert clean_text("Chop the trees first. Then build! " + "x" * 200) == "Chop the trees first. Then build!"
    for broken in ({**GOOD_REMIX, "outro": "Everyone dies at the end."},
                   {**GOOD_REMIX, "steps": GOOD_REMIX["steps"][:1] * 3},  # the same challenge three times
                   {**GOOD_REMIX, "steps": [{"challenge": "secret_base", "story": "Hi."}] * 3},
                   {"title": "No steps"}):
        with pytest.raises(ValueError):
            remix_from(broken, remix_book().challenges, "remix_1")


def test_a_ready_remix_is_used_once_then_hand_written_ones():
    calls = []

    async def compose(choices):
        calls.append(sorted(choices))
        return GOOD_REMIX
    game = FakeGame()
    master = AdventureMaster(remix_book(), AdventureStore(":memory:"), game, call=lambda n: NAMES.get(n, n),
                             rng=random.Random(1), compose=compose, remix_chance=1.0)
    assert run(master.prepare())
    assert "The Cosy Cabin" in run(master.start(SAM))["message"]
    run(master.leave(SAM))
    assert "Camp Out" in run(master.start(SAM))["message"]  # the remix was used up
    assert calls == [["bed", "logs", "village", "zombies"]]


def test_bad_remixes_are_thrown_away():
    async def compose(choices):
        return {**GOOD_REMIX, "intro": "A scary night awaits."}
    master = AdventureMaster(remix_book(), AdventureStore(":memory:"), FakeGame(), compose=compose, remix_chance=1.0)
    assert run(master.prepare()) is False
    assert "Camp Out" in run(master.start(SAM))["message"]


def test_a_closer_village_of_the_same_kind_counts():
    master, store, game = make([TRIP])
    run(master.start(SAM))  # picked the village 424 blocks south-east
    game.structures["village"] = Found(0, -50, 50)  # walking around, a closer one turns up to the north
    status = run(master.status(SAM))
    assert "There's a closer village now, so head there instead: it's about 50 blocks north of Sam" in status["message"]
    game.pos[SAM] = (0.0, 64.0, -30.0)
    assert "Step 1 done" in run(master.poll({SAM}))[0].say


def test_asking_the_way_while_the_party_arrives_doesnt_undo_the_step():
    master, store, game = make([TRIP])
    run(master.start(SAM))

    async def scenario():
        counting, go_on = asyncio.Event(), asyncio.Event()

        async def slow_count(x, z, enough):
            counting.set()
            await go_on.wait()
            return 6
        game.count_villagers = slow_count
        game.structures["village"] = Found(0, -50, 50)
        asked = asyncio.create_task(master.status(SAM))  # waits while it counts a closer village
        await counting.wait()
        game.pos[SAM] = (300.0, 64.0, 300.0)  # meanwhile they reach the one they were sent to
        assert "Step 1 done" in (await master.poll({SAM}))[0].say
        go_on.set()
        await asked
    run(scenario())
    assert store.active_for(SAM)["step"] == 1 and master.step_of(SAM) == LOGS


def test_checking_an_adventure_that_is_still_picking_its_village(caplog):
    master, _, game = make([TRIP])

    async def scenario():
        counting, go_on = asyncio.Event(), asyncio.Event()

        async def slow_count(x, z, enough):
            counting.set()
            await go_on.wait()
            return 6
        game.count_villagers = slow_count
        starting = asyncio.create_task(master.start(SAM))
        await counting.wait()
        assert await master.poll({SAM}) == []
        assert "still working out where to go" in (await master.status(SAM))["message"]
        go_on.set()
        assert (await starting)["ok"]
    run(scenario())
    assert caplog.records == []  # poll logs its errors rather than raising them


def test_steve_says_when_the_trip_changes_village():
    master, _, game = make([TRIP])
    run(master.start(SAM))
    game.structures["village"] = Found(0, -80, 80)
    (event,) = run(master.poll({SAM}))
    assert event.kind == "detour"
    assert event.say == "There's a closer village now, so head there instead: it's about 80 blocks north of Sam."
    assert run(master.poll({SAM})) == []  # said once, and not cheered as progress


def test_a_friend_far_behind_doesnt_change_where_the_party_is_going():
    master, _, game = make([TRIP])
    run(master.start(SAM))
    run(master.invite(SAM, ALEX))
    game.pos = {SAM: (200.0, 64.0, 200.0), ALEX: (-900.0, 64.0, 0.0)}
    nearest = {SAM: Found(300, 300, 141), ALEX: Found(-900, -100, 100)}

    async def locate(player, structure):
        return nearest[player]
    game.locate_structure = locate
    assert all(event.kind == "progress" for event in run(master.poll({SAM, ALEX})))
    assert master.destination(SAM, "village") == (300, 300)
