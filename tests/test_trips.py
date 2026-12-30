import asyncio

from brain.game import Found, Game
from brain.trips import MAX_CHECKS, Trips

HERE = (0.0, 64.0, 0.0)
SAM = "Sam"


class World:
    """Structures at fixed spots; locate gives the nearest one to where it's asked from."""

    def __init__(self, villages):  # {(x, z): villagers}
        self.villages, self.counted = villages, []

    def _nearest(self, x, z):
        if not self.villages:
            return None
        vx, vz = min(self.villages, key=lambda v: (v[0] - x) ** 2 + (v[1] - z) ** 2)
        return Found(vx, vz, round(((vx - x) ** 2 + (vz - z) ** 2) ** 0.5))

    async def locate_structure(self, player, target):
        return self._nearest(HERE[0], HERE[2])

    async def locate_structure_from(self, x, z, target):
        return self._nearest(x, z)

    async def count_villagers(self, x, z, enough):
        self.counted.append((x, z))
        return self.villages[(x, z)]


def find(trips, target="village"):
    return asyncio.run(trips.find(SAM, target, HERE))


def spot(found):
    return found and (found.x, found.z)


def test_an_empty_or_nearly_empty_village_is_passed_over():
    world = World({(300, 0): 0, (-900, 0): 3, (0, 1400): 8})
    assert find(Trips(world)) == Found(0, 1400, 1400)


def test_the_nearest_is_used_without_searching_further_when_it_is_good():
    world = World({(300, 0): 5, (-900, 0): 9})
    assert spot(find(Trips(world))) == (300, 0) and world.counted == [(300, 0)]


def test_a_visited_village_is_only_used_again_when_there_is_no_new_one():
    world = World({(300, 0): 6, (-900, 0): 6})
    trips = Trips(world)
    trips.arrived("village", 300, 0)
    assert spot(find(trips)) == (-900, 0)
    trips.arrived("village", -900, 0)
    assert spot(find(trips)) == (300, 0)


def test_no_good_village_in_reach():
    assert find(Trips(World({(300, 0): 0}))) is None
    assert find(Trips(World({(300, 0): None}))) is None  # its chunks never loaded
    assert find(Trips(World({(5000, 0): 9}))) is None
    assert find(Trips(World({}))) is None


def test_only_a_few_villages_are_loaded_per_search():
    world = World({(x, z): 0 for x in (-1200, -600, 600, 1200) for z in (-1000, 0, 1000)})
    assert find(Trips(world)) is None and len(world.counted) == MAX_CHECKS


def test_other_structures_go_somewhere_new_without_counting_villagers():
    world = World({(300, 0): 0, (-900, 0): 0})
    trips = Trips(world)
    assert spot(find(trips, "ruined_portal")) == (300, 0)
    trips.arrived("ruined_portal", 300, 0)
    assert spot(find(trips, "ruined_portal")) == (-900, 0) and world.counted == []


def test_visits_survive_a_restart(tmp_path):
    db = tmp_path / "quests.sqlite"
    Trips(World({}), db).arrived("village", 300, 0)
    assert Trips(World({}), db).visited("village", 300, 0)


def test_a_trip_only_switches_to_a_closer_village_that_is_new_and_lived_in():
    def closer(trips):
        return asyncio.run(trips.closer("trip", SAM, "village", HERE, 1000, 0))
    assert closer(Trips(World({(300, 0): 6}))) == (300, 0)
    assert closer(Trips(World({(300, 0): 0}))) is None
    visited = Trips(World({(300, 0): 6}))
    visited.arrived("village", 300, 0)
    assert closer(visited) is None


class Rcon:
    def __init__(self, villagers, loaded=True, forced="No force loaded chunks were found in minecraft:overworld"):
        self.villagers, self.loaded, self.forced, self.sent = villagers, loaded, forced, []

    async def command(self, c):
        self.sent.append(c)
        if c.endswith("forceload query"):
            return self.forced
        if "type=minecraft:villager" in c:
            return f"Test passed. Count: {self.villagers}" if self.villagers else "Test failed"
        return "Test passed" if "if loaded" in c and self.loaded else ""


def count(rcon, monkeypatch):
    async def no_wait(_):
        pass
    monkeypatch.setattr("brain.game.asyncio.sleep", no_wait)
    return asyncio.run(Game(rcon, "Steve").count_villagers(1000, 0, enough=4))


def test_counting_villagers_loads_the_village_and_lets_it_go(monkeypatch):
    for rcon, expected in ((Rcon(6), 6), (Rcon(2), 2), (Rcon(0), 0), (Rcon(0, loaded=False), None)):
        assert count(rcon, monkeypatch) == expected
        added = [c for c in rcon.sent if "forceload add" in c]
        assert added == ["execute in minecraft:overworld run forceload add 936 -64 1064 64"]
        assert rcon.sent[-1] == added[0].replace("add", "remove")


def test_chunks_someone_else_force_loaded_stay_loaded(monkeypatch):
    rcon = Rcon(6, forced="2 force loaded chunks were found in minecraft:overworld at: [62, 0], [500, 500]")
    count(rcon, monkeypatch)
    assert rcon.sent[-1] == "execute in minecraft:overworld run forceload add 992 0"


def test_which_way_mid_trip_answers_with_the_trips_own_village():
    from brain.knowledge import Knowledge
    from brain.tools import Toolbox
    from test_adventures import SAM as PLAYER, TRIP, make
    master, _, game = make([TRIP])
    asyncio.run(master.start(PLAYER))  # to the village 424 blocks south-east
    game.structures["village"] = Found(0, -50, 50)  # an empty one, passed over

    async def check_player(name):
        return name
    game.check_player = check_player
    box = Toolbox(None, game, Knowledge.load(), adventures=master)
    answer = asyncio.run(box.run("find_structure", {"structure": "village"}, PLAYER))
    assert "424 blocks south-east" in answer["message"]
