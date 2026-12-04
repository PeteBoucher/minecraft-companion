"""Item facts for hints (brain/knowledge/items.yaml)."""

from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).parent / "knowledge" / "items.yaml"


class Knowledge:
    def __init__(self, items: dict[str, dict]):
        self._items = items
        self._aliases = {key.replace("_", " "): key for key in items}
        for key, entry in items.items():
            for name in entry.get("names") or []:
                self._aliases[name.lower()] = key

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "Knowledge":
        return cls(yaml.safe_load(path.read_text()))

    def keys(self) -> list[str]:
        return sorted(self._items)

    def lookup(self, name: str) -> str | None:
        """Facts about an item as one paragraph, accepting keys, aliases and simple plurals."""
        name = name.strip().lower().replace("_", " ")
        key = self._aliases.get(name) or self._aliases.get(name.rstrip("s"))
        if key is None:
            return None
        entry = self._items[key]
        parts = [f"{key.replace('_', ' ')}: {entry['where']}"]
        if entry.get("tool"):
            parts.append(f"Tool: {entry['tool']}")
        if entry.get("extra"):
            parts.append(entry["extra"])
        return " ".join(parts)
