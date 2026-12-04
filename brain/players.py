"""Who's who: account names (as the server sees them) and what Steve calls each player."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).parent / "players.json"


@dataclass(frozen=True)
class Player:
    username: str
    call: str
    about: str = ""


class Roster:
    def __init__(self, players: list[Player]):
        self._by_username = {p.username.lower(): p for p in players}
        self._by_call = {p.call.lower(): p for p in players}

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "Roster":
        data = json.loads(path.read_text()) if path.exists() else {}
        return cls([Player(username, entry["call"], entry.get("about", "")) for username, entry in data.items()])

    def call(self, username: str) -> str:
        """The name Steve uses for an account. Unknown Bedrock names lose Floodgate's leading dot."""
        player = self._by_username.get(username.lower())
        return player.call if player else username.lstrip(".")

    def resolve(self, name: str) -> str:
        """Account name for whatever the model passed: a nickname, an account name, or anything else unchanged."""
        name = name.strip()
        player = self._by_call.get(name.lower()) or self._by_username.get(name.lower())
        if player is None and not name.startswith("."):
            player = self._by_username.get("." + name.lower())  # "CraftySam" -> ".CraftySam"
        return player.username if player else name

    def knows(self, name: str) -> bool:
        name = name.strip().lstrip(".").lower()
        return any(name in (key.lstrip("."), p.call.lower()) for key, p in self._by_username.items())

    def fix_names(self, text: str) -> str:
        """Capitalise the names Steve uses as written in players.json ("sam" -> "Sam")."""
        for p in self._by_call.values():
            text = re.sub(rf"\b{re.escape(p.call)}\b", p.call, text, flags=re.IGNORECASE)
        return text

    def describe(self) -> str:
        """Lines for the persona prompt."""
        lines = []
        for p in self._by_username.values():
            about = f" ({p.about})" if p.about else ""
            lines.append(f"- {p.call}{about}")
        return "\n".join(lines)
