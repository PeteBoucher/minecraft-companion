"""What Steve owns. Players can give him things to keep ("Steve, this sword is for you"):
those stay in his inventory instead of being handed back, and he fights with the best
weapon he has. Everything else he picks up still belongs to whoever dropped it.

A gift is often thrown before (or after) it's mentioned, so a named gift Steve hasn't picked
up yet is expected for a minute, and anything he picks up is only handed back automatically
after a short grace period."""

import json
import time
from collections.abc import Callable, Iterable
from pathlib import Path

DEFAULT_PATH = Path(__file__).parent.parent / "data" / "steve_keeps.json"
EXPECT_S = 60  # how long Steve waits to pick up a gift that was mentioned before it was thrown
GRACE_S = 30  # picked-up tools and weapons are handed back after this long, unless they turn out to be gifts


class Bag:
    def __init__(self, path: Path | None = DEFAULT_PATH, clock: Callable[[], float] = time.monotonic):
        self._path, self._clock = path, clock
        self.mine: set[str] = set()
        if path and path.exists():
            self.mine = set(json.loads(path.read_text()).get("items", []))
        self._expected: tuple[str, float, float] | None = None  # (what they called it, since, until)
        self._first_seen: dict[str, float] | None = None  # None until the first look

    def keep(self, items: Iterable[str]) -> None:
        self.mine |= set(items)
        self._save()

    def release(self, items: Iterable[str]) -> None:
        self.mine -= set(items)
        self._save()

    def expect(self, name: str) -> None:
        now = self._clock()
        self._expected = (name, now, now + EXPECT_S)

    def stop_expecting(self) -> None:
        self._expected = None

    def expected(self) -> tuple[str, float] | None:
        """The gift Steve is waiting to pick up, if any: (what they called it, or "", since when)."""
        if self._expected and self._clock() < self._expected[2]:
            return self._expected[0], self._expected[1]
        self._expected = None
        return None

    def new_since(self, since: float) -> set[str]:
        """Item ids Steve first picked up at or after `since` (as of the last `settled` call)."""
        return {i for i, t in (self._first_seen or {}).items() if t >= since}

    def settled(self, items: Iterable[str]) -> set[str]:
        """Of the item ids Steve carries now, the ones he's had for the grace period."""
        now = self._clock()
        present = set(items)
        if self._first_seen is None:  # first look since starting: what he has was picked up a while ago
            self._first_seen = {i: float("-inf") for i in present}
        self._first_seen = {i: t for i, t in self._first_seen.items() if i in present}
        for i in present:
            self._first_seen.setdefault(i, now)
        return {i for i, t in self._first_seen.items() if now - t >= GRACE_S}

    def _save(self) -> None:
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps({"items": sorted(self.mine)}, indent=1) + "\n")
