import asyncio
import random

from brain.buddy import STUCK_S, Buddy
from brain.game import Game
from brain.quests import Challenge, QuestBook, QuestMaster, QuestStore

SAM = ".CraftySam"
ONLINE = f"There are 2 of a max of 20 players online: Steve, {SAM}"
GET = f"scoreboard players get {SAM} q_kill_zombie"
ZOMBIES = Challenge("zombies", "quick", "defeat", "defeat 5 zombies", goal=5, mob="zombie", tip="Night.", look_mobs=("zombie",))
COAL = Challenge("coal", "quick", "collect", "collect 12 coal", goal=12, items=("coal",), tip="Cliffs.",
                 look_blocks=("coal_ore",))


class FakeRcon:
    def __init__(self, answers):
        self.answers = answers

    async def command(self, command):
        return self.answers.get(command, "")


class FakeBody:
    def __init__(self, found=None):
        self.requests, self.found = [], found

    async def request(self, cmd, **params):
        self.requests.append((cmd, params))
        if cmd == "scout":
            return {"ok": True, "message": "", "found": self.found} if self.found else {"ok": False, "message": "none"}
        return {"ok": True, "message": "ok"}


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def make(challenge, found=None):
    rcon = FakeRcon({"list": ONLINE, GET: f"{SAM} has 0 [q_kill_zombie]",
                     f"data get entity {SAM} Inventory": f"{SAM} has the following entity data: []",
                     f"data get entity {SAM} equipment": f"{SAM} has the following entity data: {{}}",
                     f"data get entity {SAM} Pos": f"{SAM} has the following entity data: [0.5d, 64.0d, 0.5d]"})
    book = QuestBook({challenge.key: challenge}, {"quick": [("bread", 6)], "long": []}, 3, [])
    game = Game(rcon, "Steve")
    quests = QuestMaster(book, QuestStore(":memory:"), game, call=lambda n: "Sam", rng=random.Random(1))
    body, clock = FakeBody(found), Clock()
    buddy = Buddy(quests, body, game, lambda: SAM, call=lambda n: "Sam", clock=clock)
    asyncio.run(quests.start(SAM, "quick"))
    buddy.started(SAM)
    return buddy, body, rcon, clock


def tick(buddy):
    return asyncio.run(buddy.tick({SAM}))


def test_leaves_the_challenge_mob_to_the_player():
    buddy, body, _, _ = make(ZOMBIES)
    tick(buddy)
    assert ("guard", {"spare": ["zombie"]}) in body.requests


def test_scouts_only_when_the_player_seems_stuck_and_shows_blocks():
    found = {"kind": "block", "name": "coal_ore", "x": 0, "y": 64, "z": -20, "distance": 20}
    buddy, body, _, clock = make(COAL, found)
    assert tick(buddy) == []
    assert not any(cmd == "scout" for cmd, _ in body.requests)
    clock.t += STUCK_S + 1
    events = tick(buddy)
    assert [e.kind for e in events] == ["hint"]
    assert "coal ore about 20 blocks north of Sam" in events[0].message
    assert ("show", {"x": 0, "y": 64, "z": -20, "username": SAM}) in body.requests
    clock.t += 60
    assert tick(buddy) == []  # same spot: not again


def test_progress_cheers_are_spaced_out():
    buddy, _, rcon, clock = make(ZOMBIES)
    tick(buddy)
    rcon.answers[GET] = f"{SAM} has 1 [q_kill_zombie]"
    assert [e.kind for e in tick(buddy)] == ["progress"]
    clock.t += 10
    rcon.answers[GET] = f"{SAM} has 2 [q_kill_zombie]"
    assert tick(buddy) == []  # too soon after the last cheer
    clock.t += 10
    rcon.answers[GET] = f"{SAM} has 5 [q_kill_zombie]"
    assert [e.kind for e in tick(buddy)] == ["done"]  # completion always gets announced


BUCKET = Challenge("bucket", "quick", "collect", "craft a bucket", items=("bucket",), tip="3 iron ingots in a V.",
                   look_blocks=("iron_ore",), makes_from=("iron_ingot", "raw_iron"), makes_each=3)
IRON_FOUND = {"kind": "block", "name": "iron_ore", "x": 0, "y": 64, "z": -20, "distance": 20}


def test_has_enough_counts_ingredients_and_finished_items():
    assert BUCKET.has_enough({"iron_ingot": 2, "raw_iron": 1})
    assert not BUCKET.has_enough({"iron_ingot": 2})
    bread = Challenge("bread", "quick", "collect", "bake 5 bread", goal=5, items=("bread",),
                      makes_from=("wheat",), makes_each=3)
    assert bread.has_enough({"bread": 4, "wheat": 3}) and not bread.has_enough({"bread": 4, "wheat": 2})
    assert not COAL.has_enough({"coal": 50})  # no ingredients listed: progress decides


def test_with_enough_ingredients_steve_says_how_to_finish_instead_of_scouting():
    buddy, body, rcon, clock = make(BUCKET, IRON_FOUND)
    rcon.answers[f"data get entity {SAM} Inventory"] = (
        f'{SAM} has the following entity data: [{{count: 3, Slot: 0b, id: "minecraft:iron_ingot"}}]')
    clock.t += STUCK_S + 1
    events = tick(buddy)
    assert [e.kind for e in events] == ["hint"]
    assert "already has enough" in events[0].message and "3 iron ingots in a V" in events[0].message
    assert not any(cmd in ("scout", "show") for cmd, _ in body.requests)
    clock.t += 60
    assert tick(buddy) == []  # reminded once


def test_stops_pointing_things_out_after_a_couple_without_progress():
    buddy, body, _, clock = make(COAL)
    spots = iter(range(1, 10))
    async def scout_somewhere_new(cmd, **params):
        body.requests.append((cmd, params))
        if cmd == "scout":
            return {"ok": True, "message": "", "found": {**IRON_FOUND, "name": "coal_ore", "x": 100 * next(spots)}}
        return {"ok": True, "message": "ok"}
    body.request = scout_somewhere_new
    kinds = []
    for _ in range(4):
        clock.t += STUCK_S + 1
        kinds += [e.kind for e in tick(buddy)]
    assert kinds == ["hint", "hint"]
    clock.t += 600
    assert [e.kind for e in tick(buddy)] == ["hint"]  # rested: one more try
