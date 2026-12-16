import asyncio

from brain.rest import BED_TRIES, LEAVE_AFTER_S, MONSTERS, NO_BED, Rest

SAM = ".CraftySam"


class FakeGame:
    bot_name = "Steve"

    def __init__(self):
        self.players = ["Steve", SAM]
        self.in_bed: set[str] = set()
        self.bed_looks = 0
        self.percent: list[int] = []

    async def online(self):
        return list(self.players)

    async def sleeping(self, player):
        return player in self.in_bed

    async def anyone_in_bed(self, but):
        self.bed_looks += 1
        return bool(self.in_bed - {but})

    async def set_sleep_percentage(self, percent):
        self.percent.append(percent)


class FakeBody:
    def __init__(self, game):
        self.game, self.sent, self.answer = game, [], {"world": {"time": 18000}}  # midnight

    async def request(self, cmd, timeout=5.0, **params):
        if cmd == "world":
            return {"ok": True, "message": "ok", **self.answer["world"]}
        self.sent.append(cmd)
        if cmd == "sleep":
            self.game.percent.append("asked")
        result = {"ok": True, "message": cmd, **self.answer.get(cmd, {})}
        if cmd == "sleep" and result["ok"]:
            self.game.in_bed.add("Steve")
        if cmd == "wake":
            self.game.in_bed.discard("Steve")
        return result


def setup(busy=False):
    game, now = FakeGame(), [0.0]
    body = FakeBody(game)

    async def release():
        assert not rest.holding
        game.percent.append(50)  # the players-only value

    rest = Rest(game, body, busy=lambda: busy, release=release, clock=lambda: now[0])
    return game, body, rest, now


def run(rest):
    asyncio.run(rest.tick())


def bed(rest):
    return asyncio.run(rest.bedtime())


def test_steve_goes_to_bed_when_a_player_does_and_gets_up_with_them():
    game, body, rest, _ = setup()
    bed(rest)
    assert body.sent == [], "nobody in bed"
    game.in_bed.add(SAM)
    assert bed(rest) == []
    assert body.sent == ["sleep"]
    bed(rest)
    assert body.sent == ["sleep"], "already asleep"
    game.in_bed.discard(SAM)  # up before morning
    bed(rest)
    assert body.sent == ["sleep", "wake"]


def test_the_night_waits_for_him_while_he_gets_to_bed():
    # Playtest: the night skipped (5 s after the player lay down) before he'd even set off.
    game, body, rest, _ = setup()
    game.in_bed.add(SAM)
    bed(rest)
    assert game.percent == [100, "asked", 50], "everyone must sleep, Steve too, until he's in; then back"
    body.answer["sleep"] = {"ok": False, "reason": "no_bed"}
    game.in_bed.clear()
    bed(rest)
    game.in_bed.add(SAM)
    bed(rest)
    assert game.percent[-3:] == [100, "asked", 50], "no bed: the night goes on without him"


def test_by_day_the_beds_are_not_looked_at():
    game, body, rest, _ = setup()
    body.answer["world"] = {"time": 6000}
    game.in_bed.add(SAM)  # (a stale reading: nobody can be in bed at noon)
    assert bed(rest) == [] and game.bed_looks == 0 and body.sent == []
    body.answer["world"] = {"time": 6000, "thunder": True}  # a thunderstorm: beds work by day
    bed(rest)
    assert game.bed_looks == 1 and body.sent == ["sleep"]


def test_no_spare_bed_is_said_once_and_not_retried():
    game, body, rest, _ = setup()
    body.answer["sleep"] = {"ok": False, "reason": "no_bed"}
    game.in_bed.add(SAM)
    assert bed(rest) == [NO_BED]
    assert bed(rest) == []
    assert body.sent == ["sleep"]
    game.in_bed.discard(SAM)  # the next night he tries again
    bed(rest)
    game.in_bed.add(SAM)
    assert bed(rest) == [NO_BED]


def test_monsters_nearby_he_tries_a_few_times():
    game, body, rest, _ = setup()
    body.answer["sleep"] = {"ok": False, "reason": "monsters"}
    game.in_bed.add(SAM)
    lines = [line for _ in range(BED_TRIES + 2) for line in bed(rest)]
    assert lines == [MONSTERS]
    assert body.sent == ["sleep"] * BED_TRIES


def test_on_an_errand_he_keeps_working_and_the_night_does_not_wait():
    game, body, rest, _ = setup(busy=True)
    game.in_bed.add(SAM)
    assert bed(rest) == []
    assert body.sent == [] and game.percent == []


def test_everyone_gone_a_while_he_logs_off_and_back_on_when_someone_joins():
    game, body, rest, now = setup()
    game.players = ["Steve"]
    run(rest)
    now[0] = LEAVE_AFTER_S - 1
    run(rest)
    assert body.sent == [], "not long enough"
    now[0] = LEAVE_AFTER_S
    run(rest)
    assert body.sent == ["leave"]
    assert not rest.present
    assert bed(rest) == [] and body.sent == ["leave"], "logged off: no bedtime"
    game.players = []
    now[0] += 60
    run(rest)
    assert body.sent == ["leave"], "nobody to come back for"
    game.players = [SAM]
    run(rest)
    assert body.sent == ["leave", "join"]
    now[0] += 5
    run(rest)
    assert body.sent == ["leave", "join"], "joining takes a moment: not asked twice at once"


def test_someone_back_before_the_time_is_up_resets_it():
    game, body, rest, now = setup()
    game.players = ["Steve"]
    run(rest)
    now[0] = LEAVE_AFTER_S - 10
    game.players = ["Steve", SAM]
    run(rest)
    game.players = ["Steve"]
    now[0] = LEAVE_AFTER_S + 10
    run(rest)
    assert body.sent == []


def test_not_in_the_middle_of_a_job():
    game, body, rest, now = setup(busy=True)
    game.players = ["Steve"]
    run(rest)
    now[0] = LEAVE_AFTER_S * 2
    run(rest)
    assert body.sent == []
