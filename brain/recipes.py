"""Exact recipes, read from the server's own jar: every crafting, smelting, stonecutting and
smithing recipe for the version we run, so Steve never has to remember (or invent) one.

The 8B model only rephrases what this returns. Recipes are turned into words a kid can follow
("top row: diamond, coast template, diamond"), item groups like #minecraft:planks become
"any planks", and items that come in many kinds with the same pattern (18 trim templates,
16 beds) are described once with a list of what changes."""

import glob
import json
import logging
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

RECIPE_DIR = "data/minecraft/recipe/"
TAG_DIR = "data/minecraft/tags/item/"
MAX_SHOWN = 3  # different recipes described in full
MAX_VARIANTS = 8
MAX_LINES = 2  # recipes posted in chat (the rest stay in Steve's notes)
CHAT_MAX = 250  # "C is cobblestone for coast, sandstone for dune, ..." entries
STATIONS = {
    "minecraft:smelting": "furnace: smelt",
    "minecraft:blasting": "blast furnace: smelt",
    "minecraft:smoking": "smoker: cook",
    "minecraft:campfire_cooking": "campfire: cook",
}
SPELLING = {"armour": "armor", "colour": "color", "grey": "gray"}
FILLER = {"the", "a", "an", "some", "any", "my", "your", "to", "of", "how", "make", "craft", "copy", "duplicate",
          "do", "you", "i", "get"}


def find_jar() -> Path | None:
    """SERVER_JAR from .env, else the newest vanilla jar the server launcher unpacked."""
    if os.getenv("SERVER_JAR"):
        return Path(os.getenv("SERVER_JAR", ""))
    jars = sorted(glob.glob(str(Path.home() / "Minecraft_server" / "versions" / "*" / "server-*.jar")))
    return Path(jars[-1]) if jars else None


def name_of(item_id: str) -> str:
    return item_id.removeprefix("minecraft:").replace("_", " ")


def words_of(text: str) -> list[str]:
    words = re.sub(r"[^a-z0-9]+", " ", text.lower().removeprefix("minecraft:")).split()
    return [SPELLING.get(w, w) for w in words]


@dataclass
class Recipe:
    kind: str
    result: str
    count: int
    text: str  # how to make it, in words
    shape: tuple = ()  # (pattern, key) for shaped crafting, to spot "same recipe, different block"
    key: dict = field(default_factory=dict)  # shaped: symbol -> words; cooking: input, station, seconds
    storage: bool = False  # unpacking a block or packing 9 nuggets: listed after the real ways to make it
    line: str = ""  # the short version posted in chat word for word


class Recipes:
    def __init__(self, recipes: list[Recipe], trims: dict[str, str] | None = None):
        self._by_result: dict[str, list[Recipe]] = {}
        for r in recipes:
            self._by_result.setdefault(r.result, []).append(r)
        self._trims = trims or {}  # template id -> how to apply it

    @classmethod
    def load(cls, jar: Path | None = None) -> "Recipes":
        jar = jar or find_jar()
        if jar is None or not jar.exists():
            log.warning("no server jar found (set SERVER_JAR); recipes unavailable")
            return cls([])
        with zipfile.ZipFile(jar) as z:
            names = z.namelist()
            tags = {n[len(TAG_DIR):-5]: json.loads(z.read(n)).get("values", [])
                    for n in names if n.startswith(TAG_DIR) and n.endswith(".json")}
            raw = [json.loads(z.read(n)) for n in names if n.startswith(RECIPE_DIR) and n.endswith(".json")]
        words = Words(tags)
        recipes, trims = [], {}
        for r in raw:
            try:
                if r["type"] == "minecraft:smithing_trim":
                    trims[r["template"]] = (f"Smithing table: put the {name_of(r['template'])}, a piece of armor and "
                                            f"a trim material ({words.ingredient(r['addition'], cap=11)}) in the "
                                            "three slots to decorate the armor (the template gets used up).")
                elif (recipe := describe(r, words)) is not None:
                    recipes.append(recipe)
            except (KeyError, TypeError):
                log.debug("skipped recipe %s", r.get("type"))
        log.info("loaded %d recipes from %s", len(recipes), jar.name)
        return cls(recipes, trims)

    def __len__(self) -> int:
        return sum(len(v) for v in self._by_result.values())

    def matches(self, name: str) -> list[str]:
        """Result ids a player means: the exact item, its singular, else every item whose name has
        all their words ("armor trim template" -> all 18 trim templates)."""
        wanted = [w for w in words_of(name) if w not in FILLER]
        if not wanted:
            return []
        key = "minecraft:" + "_".join(wanted)
        for candidate in (key, key.removesuffix("s"), key.removesuffix("es"), key + "_ingot"):  # "smelt iron"
            if candidate in self._by_result:
                return [candidate]
        singular = {w.removesuffix("s") for w in wanted}
        return sorted(r for r in self._by_result if singular <= {w.removesuffix("s") for w in words_of(r)} | set(words_of(r)))

    def lookup(self, name: str) -> str | None:
        answer = self.answer(name)
        return answer[0] if answer else None

    def answer(self, name: str) -> tuple[str, list[str]] | None:
        """(full facts for Steve's notes, short lines posted in chat word for word), or None."""
        found = self.matches(name)
        if not found:
            return None
        recipes = _merge_cooking([r for item in found for r in self._by_result[item]])
        if len(found) > 1 and (grouped := _same_shape(found, recipes)):
            text, lines = grouped
        else:
            shown = recipes[:MAX_SHOWN]
            text = " Or: ".join(r.text for r in shown)
            lines = [r.line for r in shown[:MAX_LINES] if r.line]
            if len(found) > 1:
                others = sorted({name_of(i) for i in found} - {name_of(r.result) for r in shown})
                if others:
                    text += f" (Also made: {', '.join(others[:MAX_VARIANTS])}{', and more' if len(others) > MAX_VARIANTS else ''}.)"
        templates = [i for i in found if i in self._trims]
        if templates:
            text += " " + self._trims[templates[0]]
            lines.append("To use one: smithing table, template + armor piece + trim material (like iron, gold or diamond)")
        return text, [line[:CHAT_MAX] for line in lines]


class Words:
    """Ingredients in words; item tags resolved from the jar."""

    def __init__(self, tags: dict[str, list[str]]):
        self._tags = tags

    def _expand(self, tag: str, depth: int = 0) -> list[str]:
        out = []
        for v in self._tags.get(tag.removeprefix("#").removeprefix("minecraft:"), []):
            out += self._expand(v, depth + 1) if v.startswith("#") and depth < 3 else [v]
        return out

    def ingredient(self, ing, cap: int = 3) -> str:
        if isinstance(ing, list):
            options = ing
        elif isinstance(ing, str) and ing.startswith("#"):
            options = self._expand(ing)
            if len(options) > cap:
                last = {name_of(o).split()[-1] for o in options}
                kind = last.pop() if len(last) == 1 else name_of(ing.removeprefix("#"))
                return f"{kind} (any kind)"
        else:
            options = [ing]
        names = [name_of(o) for o in options if isinstance(o, str)]
        return " or ".join(names) if names else "?"


def _count_list(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {item}" for item, n in counts.items())


def _row_words(cells: list[str]) -> str:
    """'diamond, diamond, diamond' -> '3 diamond'."""
    if len(cells) > 1 and len(set(cells)) == 1:
        return f"{len(cells)} {cells[0]}"
    return ", ".join(cells)


def describe(r: dict, words: Words) -> Recipe | None:
    kind = r["type"]
    result = r.get("result", {})
    item = result.get("id") if isinstance(result, dict) else None
    if not item:
        return None
    count = int(result.get("count", 1))
    makes = f"makes {count}" if count > 1 else "makes 1"
    what = name_of(item)
    if kind == "minecraft:crafting_shaped":
        pattern = [row for row in r["pattern"]]
        key = {k: words.ingredient(v) for k, v in r["key"].items()}
        rows = [[key.get(c, "empty") if c != " " else "empty" for c in row] for row in pattern]
        labels = {1: ["one row"], 2: ["top row", "bottom row"], 3: ["top row", "middle row", "bottom row"]}[len(rows)]
        counts: dict[str, int] = {}
        for row in pattern:
            for c in row:
                if c != " ":
                    counts[key[c]] = counts.get(key[c], 0) + 1
        small = len(pattern) <= 2 and max(len(row) for row in pattern) <= 2
        grid = "; ".join(f"{label}: {_row_words(row)}" for label, row in zip(labels, rows))
        text = (f"{what.capitalize()}: crafting table{' (or the 2x2 grid in your inventory)' if small else ''}, "
                f"{grid}. Uses {_count_list(counts)}; {makes}.")
        mine = {what: f"your {what.split()[-1]}"}  # copying a template: "your template", not its long name
        short = " | ".join(f"{label.split()[0]}: {_row_words([mine.get(c, c) for c in row])}"
                           for label, row in zip(labels, rows))
        return Recipe(kind, item, count, text, (tuple(pattern), tuple(sorted(r["key"]))), key,
                      storage=len(counts) == 1 and sum(counts.values()) == 9,
                      line=f"{what.capitalize()} ({'any grid' if small else 'crafting table'}): {short} = {count}")
    if kind == "minecraft:crafting_shapeless":
        counts = {}
        for ing in r["ingredients"]:
            w = words.ingredient(ing)
            counts[w] = counts.get(w, 0) + 1
        small = len(r["ingredients"]) <= 4
        return Recipe(kind, item, count, f"{what.capitalize()}: put {_count_list(counts)} anywhere in the crafting grid"
                                         f"{' (the inventory grid works too)' if small else ''}; {makes}.",
                      storage=len(r["ingredients"]) == 1 and count == 9,
                      line=f"{what.capitalize()}: {_count_list(counts)} in any slot = {count}")
    if kind in STATIONS:
        seconds = round(int(r.get("cookingtime", 200)) / 20)
        ingredient = words.ingredient(r["ingredient"])
        return Recipe(kind, item, count, f"{what.capitalize()}: {STATIONS[kind]} {ingredient} (about {seconds} s each); {makes}.",
                      key={"input": ingredient, "station": STATIONS[kind].split(":")[0], "seconds": seconds})
    if kind == "minecraft:stonecutting":
        return Recipe(kind, item, count, f"{what.capitalize()}: stonecutter, 1 {words.ingredient(r['ingredient'])}; {makes}.",
                      line=f"{what.capitalize()}: stonecutter, 1 {words.ingredient(r['ingredient'])} = {count}")
    if kind == "minecraft:smithing_transform":
        parts = f"{words.ingredient(r['template'])} + {words.ingredient(r['base'])} + {words.ingredient(r['addition'])}"
        return Recipe(kind, item, count, f"{what.capitalize()}: smithing table with {words.ingredient(r['template'])}, "
                                         f"{words.ingredient(r['base'])} and {words.ingredient(r['addition'])}.",
                      line=f"{what.capitalize()}: smithing table, {parts}")
    if kind == "minecraft:crafting_transmute":
        return Recipe(kind, item, count, f"{what.capitalize()}: crafting grid, {words.ingredient(r['input'])} plus "
                                         f"{words.ingredient(r['material'])} (it keeps what's inside).",
                      line=f"{what.capitalize()}: {words.ingredient(r['input'])} + {words.ingredient(r['material'])}")
    return None  # special recipes (fireworks, banner copies, repairs) and brewing


ORDER = ["minecraft:crafting_shaped", "minecraft:crafting_shapeless", "cooking", "minecraft:smithing_transform",
         "minecraft:stonecutting", "minecraft:crafting_transmute"]


def _merge_cooking(recipes: list[Recipe]) -> list[Recipe]:
    """Furnace, blast furnace, smoker and campfire recipes for one item become one line
    ('Furnace or blast furnace: put in raw iron, iron ore or deepslate iron ore'). Crafting comes
    first, then cooking, and unpacking a block or packing nuggets last."""
    out, cooking = [], {}
    for r in recipes:
        if r.kind not in STATIONS:
            out.append(r)
            continue
        c = cooking.setdefault(r.result, {"stations": [], "inputs": [], "seconds": r.key["seconds"], "count": r.count})
        for k, v in (("stations", r.key["station"]), ("inputs", r.key["input"])):
            if v not in c[k]:
                c[k].append(v)
    for result, c in cooking.items():
        stations = sorted(c["stations"], key=lambda st: list(STATION_ORDER).index(st))
        inputs = ", ".join(c["inputs"][:-1]) + " or " + c["inputs"][-1] if len(c["inputs"]) > 1 else c["inputs"][0]
        out.append(Recipe("cooking", result, c["count"], line=f"{name_of(result).capitalize()}: "
                          f"{' or '.join(stations)}, with {inputs}", text=
                          f"{name_of(result).capitalize()}: {' or '.join(stations).capitalize()}, put in {inputs} "
                          f"(about {c['seconds']} s each in a furnace); makes {c['count']} each."
                          + (" (You only get ore blocks by mining with a Silk Touch pickaxe; normally mining the "
                             "ore gives you the item straight away.)"
                             if any(i.endswith(" ore") and not i.startswith("raw") for i in c["inputs"])
                             and not any(i.startswith("raw ") for i in c["inputs"]) else "")))
    return sorted(out, key=lambda r: (r.storage, ORDER.index(r.kind) if r.kind in ORDER else len(ORDER)))


STATION_ORDER = ("furnace", "smoker", "blast furnace", "campfire")


def _same_shape(found: list[str], recipes: list[Recipe]) -> tuple[str, list[str]] | None:
    """Many kinds with one shaped recipe each that differ in one ingredient: describe the first and
    list what changes ('cobblestone for coast, sandstone for dune'). The item itself as an
    ingredient (copying a template) doesn't count as a difference."""
    shapes: dict[tuple, list[Recipe]] = {}
    for r in recipes:
        if r.shape and not r.storage:
            shapes.setdefault(r.shape, []).append(r)
    if not shapes:
        return None
    shaped = max(shapes.values(), key=len)
    if len(shaped) < 3 or len({r.result for r in shaped}) != len(shaped):
        return None
    odd = sorted({name_of(i) for i in found} - {name_of(r.result) for r in shaped})
    first = shaped[0]
    differing = [k for k in first.key if len({r.key[k] for r in shaped}) > 1
                 and not all(r.key[k] == name_of(r.result) for r in shaped)]
    if len(differing) != 1:
        return None
    k = differing[0]
    prefix = os.path.commonprefix([name_of(r.result)[::-1] for r in shaped])[::-1]  # shared ending: " bed"
    variants = [f"{r.key[k]} for {name_of(r.result).removesuffix(prefix).strip() or name_of(r.result)}"
                for r in shaped if r.key[k] != name_of(r.result)]
    variants = [v for v in variants if not v.startswith(name_of(first.result))] or variants
    shown = ", ".join(variants[:MAX_VARIANTS]) + (", and more" if len(variants) > MAX_VARIANTS else "")
    copies = any(v == name_of(first.result) for v in first.key.values())
    text = (f"There are {len(shaped)} kinds{(' of' + prefix) if prefix.strip() else ''}, all made the same way"
            f"{' (to copy one, you need the one you have)' if copies else ''}. "
            f"{first.text} The {first.key[k]} changes with the kind: {shown}."
            + (f" (Not the same thing: {', '.join(odd[:MAX_VARIANTS])}.)" if odd else ""))
    last = {r.key[k].split()[-1] for r in shaped}
    matching = f"matching {last.pop() if len(last) == 1 else 'block'}"  # "matching wool", "matching block"
    generic = prefix.strip().capitalize() or name_of(first.result).capitalize()
    line = first.line.replace(first.key[k], matching).replace(name_of(first.result).capitalize(), generic, 1)
    changes = _fit(f"{matching.capitalize()}: ", [f"{r.key[k]} ({name_of(r.result).removesuffix(prefix).strip()})"
                                                  for r in shaped])
    return text, [line, changes]


def _fit(start: str, items: list[str]) -> str:
    """As many items as fit in one chat line, then '...'."""
    line = start
    for i, item in enumerate(items):
        piece = (", " if i else "") + item
        if len(line) + len(piece) > CHAT_MAX - 5:
            return line + ", ..."
        line += piece
    return line
