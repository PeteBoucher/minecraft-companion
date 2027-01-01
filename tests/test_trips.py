import asyncio
import re

import pytest

from brain.game import Found, Game
from brain.trips import MAX_CHECKS, Trips

HERE = (0.0, 64.0, 0.0)
SAM = "Sam"


@pytest.fixture(autouse=True)
def no_gaps(monkeypatch):
    monkeypatch.setattr("brain.trips.LOCATE_GAP_S", 0, raising=False)


class World:
    """Structures at fixed spots; locate gives the nearest one to where it's asked from."""

    def __init__(self, villages):  # {(x, z): villagers}
        self.villages, self.counted, self.searches = villages, [], 0

    def _nearest(self, x, z):
        if not self.villages:
            return None
        vx, vz = min(self.villages, key=lambda v: (v[0] - x) ** 2 + (v[1] - z) ** 2)
        return Found(vx, vz, round(((vx - x) ** 2 + (vz - z) ** 2) ** 0.5))

    async def locate_structure(self, player, target):
        return self._nearest(HERE[0], HERE[2])

    async def locate_structure_from(self, x, z, target):
        self.searches += 1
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


def test_empty_new_villages_dont_use_up_the_checks_for_a_known_good_one():
    world = World({(300, 0): 0, (-600, 0): 0, (0, 700): 0, (0, -900): 6})
    trips = Trips(world)
    trips.arrived("village", 0, -900)
    assert spot(find(trips)) == (0, -900)


def test_a_village_that_was_slow_to_load_is_counted_again_next_time():
    world = World({(300, 0): None})
    trips = Trips(world)
    assert find(trips) is None
    world.villages[(300, 0)] = 6
    assert spot(find(trips)) == (300, 0)


def test_no_searching_around_when_the_nearest_is_out_of_reach():
    for world in (World({}), World({(5000, 0): 9})):
        assert find(Trips(world)) is None and world.searches == 0


def test_a_nearest_just_out_of_reach_can_hide_a_closer_one():
    """Seen in a playtest: locate said 2047 blocks, with another village 1432 blocks away."""
    world = World({(1334, -522): 6, (-1642, 1222): 6})

    async def not_really_the_nearest(player, target):
        return Found(-1642, 1222, 2047)
    world.locate_structure = not_really_the_nearest
    assert spot(find(Trips(world))) == (1334, -522)


def test_a_trip_doesnt_swap_between_neighbouring_villages():
    """Seen in a playtest: villages at -2560,400 and -2496,560 had Steve pointing south, then north."""
    def closer(x, z, **kw):
        world = World({(-2560, 400): 5, (-2496, 560): 7})
        nearest = world._nearest(x, z)

        async def locate(player, target):
            return nearest
        world.locate_structure = locate
        return asyncio.run(Trips(world).closer("trip", SAM, "village", (x, 64.0, z), -2560, 400, **kw))
    assert closer(-2450.0, 900.0) is None  # closer to the other one, but not worth a change of plan
    assert closer(-2490.0, 570.0) == (-2496, 560)  # walked right into it: that counts


def test_only_the_closest_of_a_party_changes_the_trip():
    def closer(x):
        world = World({(x, 0): 6})
        return asyncio.run(Trips(world).closer("trip", SAM, "village", HERE, 1500, 0, leading=False))
    assert closer(300) is None and closer(30) == (30, 0)


def test_what_steve_keeps_quiet_about():
    trips = Trips(World({(300, 0): 0, (-900, 0): 2, (0, 1400): 8}))
    assert not trips.passed_over("village", 300, 0, [None])  # not counted yet: who knows
    find(trips)
    assert trips.passed_over("village", 300, 0, [None])  # empty
    assert not trips.passed_over("village", -900, 0, [None])  # small, but people live there
    assert trips.passed_over("village", -900, 0, [None, (0, 1400)])  # a trip is going to another one
    assert not trips.passed_over("village", 0, 1400, [None, (0, 1400)])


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
        assert added[0] == "execute in minecraft:overworld run forceload add 992 0"  # the middle first
        assert len(added) == (9 if expected == 6 else 81)  # no more than it needs to see enough villagers
        assert rcon.sent[-1] == "execute in minecraft:overworld run forceload remove 936 -64 1064 64"


def test_the_server_gets_time_to_catch_up_while_it_generates_a_village(monkeypatch):
    now, slept = [0.0], []

    class Slow(Rcon):
        async def command(self, c):
            if "forceload add" in c:
                assert len(c.split("add ")[1].split()) == 2  # a single chunk, never a whole area
                now[0] += 0.056  # the playtest: 81 chunks in 4.5 seconds
            return await super().command(c)

    async def sleep(seconds):
        slept.append(seconds)
    monkeypatch.setattr("brain.game.time.monotonic", lambda: now[0])
    monkeypatch.setattr("brain.game.asyncio.sleep", sleep)
    assert asyncio.run(Game(Slow(6), "Steve").count_villagers(1000, 0, enough=4)) == 6
    assert len(slept) == 9 and min(slept) > 0.1


class Server:
    """Keeps track of which chunks are force-loaded, like the real one."""

    def __init__(self, forced=(), villagers=0):
        self.forced, self.villagers, self.most, self.fail_on = set(forced), villagers, 0, None

    async def command(self, c):
        await asyncio.sleep(0)  # let other tasks in, as the real connection does
        if self.fail_on and self.fail_on in c:
            raise ConnectionError("server gone")
        if c.endswith("forceload query"):
            if not self.forced:
                return "No force loaded chunks were found in minecraft:overworld"
            return (f"{len(self.forced)} force loaded chunks were found in minecraft:overworld at: "
                    + ", ".join(f"[{x}, {z}]" for x, z in sorted(self.forced)))
        if m := re.search(r"forceload (add|remove) (-?\d+) (-?\d+)(?: (-?\d+) (-?\d+))?$", c):
            x1, z1 = int(m[2]), int(m[3])
            x2, z2 = int(m[4] or x1), int(m[5] or z1)
            area = {(x, z) for x in range(x1 >> 4, (x2 >> 4) + 1) for z in range(z1 >> 4, (z2 >> 4) + 1)}
            self.forced = self.forced | area if m[1] == "add" else self.forced - area
            self.most = max(self.most, len(self.forced))
            return ""
        if "type=minecraft:villager" in c:
            return f"Test passed. Count: {self.villagers}" if self.villagers else "Test failed"
        return "Test passed" if "if loaded" in c else ""


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr("brain.game.VILLAGE_TRIES", 8)
    real = asyncio.sleep
    monkeypatch.setattr("brain.game.asyncio.sleep", lambda _: real(0))


def test_chunks_someone_else_force_loaded_stay_loaded(quick):
    theirs = {(62, 0), (500, 500)}
    server = Server(theirs, villagers=6)
    assert asyncio.run(Game(server, "Steve").count_villagers(1000, 0, enough=4)) == 6
    assert server.forced == theirs and server.most == 2 + 9


def test_two_counts_at_once_leave_nothing_loaded(quick):
    async def both():
        game = Game(server, "Steve")
        return await asyncio.gather(game.count_villagers(1000, 0, enough=4), game.count_villagers(1040, 0, enough=4))
    server = Server()
    assert asyncio.run(both()) == [0, 0]
    assert server.forced == set() and server.most == 81


def test_chunks_left_by_a_lost_connection_are_released_later(quick, tmp_path):
    async def scenario():
        game = Game(server, "Steve", borrowed_file=tmp_path / "borrowed.json")
        original = server.command

        async def command(c):
            if "type=minecraft:villager" in c:
                server.fail_on = " "  # goes away mid-count, and stays away: every command has a space
            return await original(c)
        server.command = command
        with pytest.raises(ConnectionError):
            await game.count_villagers(1000, 0, enough=4)
        assert len(server.forced) == 1 + 9
        await game.release_leftovers()  # still gone: kept on record
        assert len(server.forced) == 1 + 9
        server.fail_on, server.command = None, original
        await game.release_leftovers()
    server = Server({(62, 0)})
    asyncio.run(scenario())
    assert server.forced == {(62, 0)}


def test_chunks_left_by_a_killed_brain_are_released_by_the_next_one(quick, tmp_path):
    record = tmp_path / "data" / "borrowed.json"

    class Killed(BaseException):
        pass

    async def killed_mid_count():
        game = Game(server, "Steve", borrowed_file=record)

        async def die(*_):
            raise Killed
        async def nothing():
            pass
        releases = iter((nothing, die))  # a killed process never gets to release anything
        game._count_loaded, game._release_borrowed = die, lambda: next(releases)()
        with pytest.raises(Killed):
            await game.count_villagers(1000, 0, enough=4)

    async def restarted():
        game = Game(server, "Steve", borrowed_file=record)
        await game.release_leftovers()
        assert server.forced == {(62, 0)}
        assert await game.count_villagers(1000, 0, enough=4) == 0

    server = Server({(62, 0)})
    asyncio.run(killed_mid_count())
    assert len(server.forced) == 81
    asyncio.run(restarted())
    assert server.forced == {(62, 0)}


def test_nothing_is_loaded_when_the_record_cannot_be_kept(quick, tmp_path):
    (tmp_path / "file").write_text("in the way")
    server = Server()
    game = Game(server, "Steve", borrowed_file=tmp_path / "file" / "borrowed.json")
    assert asyncio.run(game.count_villagers(1000, 0, enough=4)) is None and server.most == 0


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
