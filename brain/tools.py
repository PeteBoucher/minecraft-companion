"""Tools the decide step may call. Each is validated here; results are plain facts
({ok, message}) that the persona step turns into Steve's words."""

import asyncio
import logging
import math
import re
import time
from collections.abc import Callable
from typing import Protocol

from .game import (BIOMES, DIMENSION_NAMES, GEAR_ITEMS, GEAR_SUFFIXES, STRUCTURES, Found, Game, compass,
                   describe_sky, is_valuable)
from .bag import Bag
from .recipes import Recipes
from .wiki import Wiki
from .knowledge import Knowledge
from .adventures import AdventureMaster
from .builds import Builds
from .errands import Errands
from .quests import QuestMaster

LEASH = 32  # blocks: further than this from the player he's with and Steve has fallen behind...
LEASH_S = 8  # ...for this long (he may just be catching up), so he teleports to them
LEASH_FAR = 96  # this far, or in another dimension: teleport straight away
WEAPON_SUFFIXES = ("_sword", "_axe", "_spear")
GIFT_RECENT_S = 60  # "keep this": the things Steve picked up in the last minute
VAGUE = {"", "this", "it", "these", "that", "those", "them", "thing", "things", "stuff", "item", "items"}
WIKI_TIMEOUT_S = 8.0  # search plus page fetch
LOCATE_COOLDOWN_S = 10.0  # locate can stall the server for a moment; one per player per 10 s




log = logging.getLogger(__name__)


def _item(item_id: str) -> str:
    return item_id.replace("_", " ")


def _item_key(name: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", name.lower().removeprefix("minecraft:")).strip("_")
    return re.sub(r"^(the|some|any|your|my|a|an)_", "", key)


def matching_items(name: str, slots: list) -> list:
    """The stacks a player means by `name`: exact ids first ('wheat' isn't 'wheat_seeds'),
    then plurals, then any id containing the word ('pickaxe' finds a stone_pickaxe)."""
    key = _item_key(name)
    for keys in ({key}, {key.removesuffix("s"), key.removesuffix("es")}):
        found = [s for s in slots if s.item in keys]
        if found:
            return found
    return [s for s in slots if key and key.removesuffix("s") in s.item]


def _player_param(description: str) -> dict:
    return {"type": "string", "description": description}


def tool_schemas(knowledge: Knowledge) -> list[dict]:
    def fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
        params = {"type": "object", "properties": properties or {}}
        if required:
            params["required"] = required
        return {"type": "function", "function": {"name": name, "description": description, "parameters": params}}

    return [
        fn("come_to", "Walk over to a player. Use when someone asks Steve to come here, come down, or join them.",
           {"player": _player_param("Player to walk to")}, ["player"]),
        fn("follow", "Keep following a player around until told to stop.",
           {"player": _player_param("Player to follow")}, ["player"]),
        fn("defend", "Help a player fight the monsters or raiders around them right now (help me fight, protect me, "
                     "kill the pillagers, attack the zombies, we're under attack). Steve stays with them and fights every "
                     "hostile mob near them until they're all gone.",
           {"player": _player_param("Player to help")}, ["player"]),
        fn("stay", "Stop moving and stay put. Use when asked to stop, wait, or stay."),
        fn("use_door", "Open or close the door, trapdoor or gate next to Steve (shut the door, open the gate).",
           {"action": {"type": "string", "enum": ["open", "close"]}}, ["action"]),
        fn("find_structure", "Find the nearest structure (village, mineshaft, temple, fortress, ...) from the speaker.",
           {"structure": {"type": "string", "enum": sorted(STRUCTURES)}}, ["structure"]),
        fn("find_biome", "Find the nearest biome of a kind (cherry grove, desert, jungle, ...) from the speaker.",
           {"biome": {"type": "string", "enum": sorted(BIOMES)}}, ["biome"]),
        fn("item_info", "Facts about where to find or how to get an item, ore or mob drop.",
           {"item": {"type": "string", "enum": knowledge.keys()}}, ["item"]),
        fn("how_to_craft", "The exact recipe to craft, smelt, cook or smith an item, or to copy a smithing template "
           "(how do I make a bucket? how do I copy an armor trim?).",
           {"item": {"type": "string", "description": "The item they want to make, in their words (bucket, armor trim, bed)"}},
           ["item"]),
        fn("look_it_up", "Look up how something in Minecraft works on the Minecraft Wiki: a mob, block, item, "
           "mechanic or feature (what does a sniffer do? how do villagers breed? how do copper golems work?). "
           "Only when no other tool fits.",
           {"topic": {"type": "string", "description": "A few words to search for (sniffer, villager breeding)"}},
           ["topic"]),
        fn("time_and_weather", "The time of day and weather where the speaker is: is it day or night, how long until "
           "dark or morning, is there time to get somewhere before dark, is it raining, can we sleep yet."),
        fn("where_is", "Where a player is right now (coordinates, dimension, direction from the speaker).",
           {"player": _player_param("Player to look up; the speaker if they ask about themselves")}, ["player"]),
        fn("check_inventory", "What a player is holding, wearing or carrying (hand, armour, tools, items).",
           {"player": _player_param("Player whose inventory to check; usually the speaker")}, ["player"]),
        fn("nearby_mobs", "Which mobs and animals are near a player right now (are there monsters around?).",
           {"player": _player_param("Player to look around; usually the speaker")}, ["player"]),
        fn("give_back_items", "Give a player things Steve is carrying: everything he picked up ('give me my stuff back'), "
           "or one item they ask for ('give me the wheat', 'do you have any wheat?', 'can I have your bread?').",
           {"player": _player_param("Player to give the items to; usually the speaker"),
            "item": {"type": "string", "description": "The item they asked for, if they named one (wheat, bread, pickaxe)"}},
           ["player"]),
        fn("take_gift", "A player gives Steve something to keep or carry for them (this sword is for you, keep this, "
           "take these, hold onto this for me, use this to fight).",
           {"item": {"type": "string", "description": "What they're giving him, if they say (sword, bread, torches)"}}),
        fn("steve_inventory", "What Steve himself is carrying or holding (what do you have?, what's in your pockets?)."),
        fn("start_challenge", "Give the speaker a new challenge (quest, mission, task, something to do).",
           {"length": {"type": "string", "enum": ["quick", "long"],
                       "description": "quick for a short session or when they say quick/short/easy; long for a big, hard or epic one"}},
           ["length"]),
        fn("check_challenge", "How the speaker is doing on their challenge (progress, am I done yet?, what was my quest?)."),
        fn("give_up_challenge", "The speaker wants to give up, cancel, skip or quit their current challenge."),
        fn("start_adventure", "Start an adventure: a story with several steps that friends can do together."),
        fn("adventure_status", "How the speaker's adventure is going (which step, progress, what's next)."),
        fn("invite_to_adventure", "Add another player to the speaker's adventure (join us, add Sam to our adventure).",
           {"player": _player_param("Player to add to the adventure")}, ["player"]),
        fn("leave_adventure", "The speaker wants to leave, quit or stop their adventure."),
        fn("gather", "Send Steve off on his own to gather a resource and bring it back or store it "
           "(get me 20 sand, go and dig some dirt, chop some oak wood, fetch cobblestone and put it in the chest).",
           {"item": {"type": "string", "description": "What to gather, in their words (sand, dirt, cobblestone, clay, wood, oak logs)"},
            "count": {"type": "integer", "description": "How many they asked for (16 if they don't say)"},
            "deliver": {"type": "string", "enum": ["me", "chest"],
                        "description": "chest if they say to put it in the (storage) chest, otherwise me"}},
           ["item"]),
        fn("mine", "Send Steve mining for ore: back down his own mine for it if he has one near, else a new one "
           "from where he is, the way the speaker faces; a staircase down to the level that ore is best found at "
           "and a tunnel along it (dig a mine for iron, go mining for coal, start a coal mine here). Only for ore: "
           "coal, copper, iron, lapis, gold or redstone.",
           {"item": {"type": "string", "description": "The ore, in their words (iron, coal, gold, redstone)"},
            "here": {"type": "boolean", "description": "True only if their words include 'here' or 'new mine' "
                                                      "(start a coal mine here). Otherwise false: he goes back to "
                                                      "his own mine"},
            "count": {"type": "integer", "description": "How many they asked for (16 if they don't say)"},
            "deliver": {"type": "string", "enum": ["me", "chest"],
                        "description": "chest if they say to put it in the (storage) chest, otherwise me"}},
           ["item"]),
        fn("errand_status", "What Steve is busy doing on his errand and which errands are waiting in his queue "
           "(what are you doing? how's the digging going? what's next?)."),
        fn("carry_on_errands", "Steve should carry on with the errands waiting in his queue after being called back "
           "or told to stay (carry on, get back to work, keep going with the errands)."),
        fn("forget_errands", "Steve should forget the errands waiting in his queue (forget the errands, never mind "
           "the rest, clear your list)."),
        fn("plan_build", "A player asks Steve to build something (build a wall here, make a cobblestone wall 10 long, "
           "build a bridge across the river). He works out the blocks and asks before building anything.",
           {"shape": {"type": "string", "enum": ["wall", "bridge", "plain_bridge"],
                      "description": "bridge: 3 wide with walls along the sides; plain_bridge: 1 block wide, no walls "
                                     "(only if they say plain, simple or narrow)"},
            "length": {"type": "integer", "description": "A wall: how long, in blocks (8 if they don't say; at most 32). "
                                                        "A bridge goes as far as the other side by itself"},
            "height": {"type": "integer", "description": "A wall: how high, in blocks (2 if they don't say; at most 8)"},
            "material": {"type": "string", "description": "What to build it from, in their words (cobblestone, oak planks, bricks)"}},
           ["shape"]),
        fn("confirm_build", "The speaker says yes to the build Steve just described (yes, go ahead, build it, do it).",
           {"now": {"type": "boolean", "description": "True if they want it built now with the blocks he has, as far "
                                                      "as they go (build what you've got), not gathered for first"}}),
        fn("cancel_build", "The speaker says no to the build Steve just described (no, don't, never mind)."),
        fn("gather_for_build", "The speaker tells Steve to gather the blocks for the build he described first "
           "(get the cobblestone first, gather what you need, go get more blocks)."),
        fn("undo_build", "Take down the last thing Steve built and pick the blocks back up (take that down, remove "
           "the wall, undo that)."),
        fn("set_storage_chest", "The speaker shows Steve the chest to store things in (this is the storage chest, "
           "put stuff in this chest from now on)."),
    ]


class Body(Protocol):
    async def request(self, cmd: str, **params) -> dict: ...


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


class Toolbox:
    def __init__(self, body: Body, game: Game, knowledge: Knowledge, call: Callable[[str], str] = lambda n: n,
                 quests: QuestMaster | None = None, adventures: AdventureMaster | None = None,
                 clock: Callable[[], float] = time.monotonic, bag: Bag | None = None, recipes: Recipes | None = None,
                 wiki: Wiki | None = None, errands: Errands | None = None, builds: Builds | None = None):
        self._body, self._game, self._knowledge, self._call, self._clock = body, game, knowledge, call, clock
        self._behind_since: float | None = None
        self._bag = bag or Bag(path=None, clock=clock)
        self._recipes = recipes or Recipes([])
        self._wiki = wiki
        self._quests = quests
        self._adventures = adventures
        self._errands = errands
        self._builds = builds
        self._last_locate: dict[str, float] = {}
        self._wants_coords = False
        self._last_move: tuple[str, str] | None = None

    async def run(self, name: str, args: dict, asker: str, wants_coords: bool = False) -> dict:
        """wants_coords: the player asked for exact coordinates, so locate results include them."""
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return _fail(f"unknown tool {name}")
        self._wants_coords = wants_coords
        return await handler(args, asker)

    async def _tool_time_and_weather(self, args: dict, asker: str) -> dict:
        player = await self._game.check_player(asker)
        if player is None:
            return _fail("couldn't find the speaker")
        dimension = await self._game.dimension(player)
        if dimension in ("the_nether", "the_end"):
            return {"ok": True, "message": f"{self._call(player)} is in {DIMENSION_NAMES[dimension]}: there's no sun, "
                                           f"day, night or weather there, so time doesn't matter (beds explode there!)"}
        world = await self._body.request("world")
        if not world["ok"] or "time" not in world:
            return _fail("Steve can't see the sky right now")
        biome = await self._game.biome(player)
        return {"ok": True, "message": describe_sky(int(world["time"]), bool(world.get("raining")),
                                                    bool(world.get("thunder")), biome)}

    # ---- body ----

    async def _tool_stay(self, args: dict, asker: str) -> dict:
        self._last_move = None
        if self._errands:
            self._errands.halt()
        return await self._body.request("stay")

    async def _tool_use_door(self, args: dict, asker: str) -> dict:
        action = args.get("action")
        if action not in ("open", "close"):
            return _fail("say whether to open or close it")
        return await self._body.request("door", timeout=15.0, action=action)

    def following(self) -> str | None:
        """The player Steve was last told to follow (and is still with), if any."""
        return self._last_move[1] if self._last_move and self._last_move[0] in ("follow", "come_to", "defend") else None

    async def keep_up(self) -> dict | None:
        """Steve's leash: if the player he's with got far ahead (sprinting, a boat, a portal, a cliff he
        can't climb), teleport next to them instead of waiting to be called."""
        player = self.following()
        if player is None or (self._builds and self._builds.busy) or await self._game.check_player(player) is None:
            self._behind_since = None  # building (or fetching blocks for it) he's off the leash
            return None
        (bot_dim, bot_pos), dim, pos = await self._game.bot_where(), await self._game.dimension(player), \
            await self._game.position(player)
        if None in (bot_dim, bot_pos, dim, pos):
            return None
        distance = sum((a - b) ** 2 for a, b in zip(bot_pos, pos)) ** 0.5
        now = self._clock()
        if bot_dim == dim and distance <= LEASH:
            self._behind_since = None
            return None
        if bot_dim == dim and distance <= LEASH_FAR:
            if self._behind_since is None:
                self._behind_since = now
            if now - self._behind_since < LEASH_S:
                return None  # maybe he's just a few steps behind; give the pathfinder a moment
        self._behind_since = None
        cmd = self._last_move[0]
        await self._game.teleport_bot_to(player)
        await asyncio.sleep(1.5)  # let the bot's client load the new area
        result = await self._body.request(cmd, username=player)
        if result["ok"]:
            result["message"] = f"fell behind {self._call(player)}, so teleported next to them"
        return result

    async def _tool_come_to(self, args: dict, asker: str) -> dict:
        return await self._move("come_to", args)

    async def _tool_follow(self, args: dict, asker: str) -> dict:
        return await self._move("follow", args)

    async def _tool_defend(self, args: dict, asker: str) -> dict:
        return await self._move("defend", {"player": args.get("player") or asker})

    async def _move(self, cmd: str, args: dict) -> dict:
        player = await self._game.check_player(str(args.get("player", "")))
        if player is None:
            return _fail(f"{args.get('player')!r} is not online")
        if self._errands and self._errands.busy:
            await self._errands.recall(player)  # the body drops the errand; what he has goes to this player
        self._last_move = (cmd, player)
        result = await self._body.request(cmd, username=player)
        if result["ok"] or "too far" not in result["message"]:
            return result
        # Out of sight (or another dimension): Steve teleports over, then walks/follows.
        await self._game.teleport_bot_to(player)
        await asyncio.sleep(1.5)  # let the bot's client load the new area
        result = await self._body.request(cmd, username=player)
        if result["ok"]:
            result["message"] = f"teleported next to {self._call(player)} (they were far away), then {result['message']}"
        return result

    async def recover_path(self) -> dict:
        """The body couldn't find a walkable path (Steve never digs or builds): teleport to the
        player he was heading for and carry on with the same command."""
        if self._last_move is None:
            return _fail("not heading anywhere")
        cmd, player = self._last_move
        if await self._game.check_player(player) is None:
            return _fail(f"{player} is no longer online")
        await self._game.teleport_bot_to(player)
        await asyncio.sleep(1.5)
        result = await self._body.request(cmd, username=player)
        if result["ok"]:
            result["message"] = f"no path, so teleported next to {self._call(player)}"
        return result

    # ---- lookups ----

    async def _tool_how_to_craft(self, args: dict, asker: str) -> dict:
        item = str(args.get("item", "")).strip()
        answer = self._recipes.answer(item)
        if answer:
            text, lines = answer
            return {"ok": True, "message": f"recipe from the game itself: {text}", "say": lines}
        facts = self._knowledge.lookup(item)
        if facts:
            return {"ok": True, "message": f"no crafting recipe, but: {facts}"}
        return _fail(f"no recipe for {item!r}: it can't be crafted (it's found, mined, dropped by mobs or traded), "
                     "or it's called something else")

    async def _tool_look_it_up(self, args: dict, asker: str) -> dict:
        topic = str(args.get("topic", "")).strip()[:80]
        facts = self._knowledge.lookup(topic)
        if facts:
            return {"ok": True, "message": f"from Steve's notebook: {facts}"}  # hand-written notes win
        if self._wiki is None:
            return _fail("Steve can't look things up right now")
        try:
            found = await asyncio.wait_for(self._wiki.look_up(topic), WIKI_TIMEOUT_S)
        except Exception as e:
            log.warning("wiki lookup for %r failed: %s", topic, e)
            return _fail("couldn't reach the Minecraft Wiki right now")
        if not found:
            return _fail(f"the Minecraft Wiki has nothing about {topic!r}")
        title, summary = found
        return {"ok": True, "message": f"from the Minecraft Wiki page '{title}': {summary}"}

    async def _tool_item_info(self, args: dict, asker: str) -> dict:
        facts = self._knowledge.lookup(str(args.get("item", "")))
        return {"ok": True, "message": facts} if facts else _fail(f"no notes about {args.get('item')!r}")

    async def _tool_where_is(self, args: dict, asker: str) -> dict:
        player = await self._game.check_player(str(args.get("player") or asker))
        if player is None:
            return _fail(f"{args.get('player')!r} is not online")
        pos, dim = await self._game.position(player), await self._game.dimension(player)
        if pos is None:
            return _fail(f"couldn't find {self._call(player)}")
        x, y, z = (round(v) for v in pos)
        message = f"{self._call(player)} is in {DIMENSION_NAMES.get(dim, dim)} at x={x}, y={y}, z={z}"
        if player.lower() != asker.lower():
            asker_pos, asker_dim = await self._game.position(asker), await self._game.dimension(asker)
            if asker_pos and asker_dim == dim:
                dx, dz = pos[0] - asker_pos[0], pos[2] - asker_pos[2]
                message += f", {round((dx * dx + dz * dz) ** 0.5)} blocks {compass(dx, dz)} of {self._call(asker)}"
            elif asker_dim != dim:
                message += f" ({self._call(asker)} is in {DIMENSION_NAMES.get(asker_dim, asker_dim)})"
        return {"ok": True, "message": message}

    async def _tool_check_inventory(self, args: dict, asker: str) -> dict:
        player = await self._game.check_player(str(args.get("player") or asker))
        if player is None:
            return _fail(f"{args.get('player')!r} is not online")
        who = self._call(player)
        held, worn, items = await self._game.held(player), await self._game.equipment(player), await self._game.inventory(player)
        parts = [f"{who} is holding {_item(held)} in their hand" if held else f"{who}'s hand is empty"]
        if worn.get("offhand"):
            parts.append(f"{_item(worn['offhand'])} in their offhand")
        armour = [_item(worn[slot]) for slot in ("head", "chest", "legs", "feet") if worn.get(slot)]
        if armour:
            parts.append("wearing " + ", ".join(armour))
        gear = sorted(k for k in items if k.endswith(GEAR_SUFFIXES) or k in GEAR_ITEMS)
        if gear:
            parts.append("tools and weapons: " + ", ".join(_item(k) for k in gear))
        rest = sorted(((n, k) for k, n in items.items() if k not in gear), reverse=True)[:12]
        if rest:
            parts.append("other items: " + ", ".join(f"{n} {_item(k)}" for n, k in rest))
        elif not gear:
            parts.append("nothing else in their inventory")
        return {"ok": True, "message": "; ".join(parts)}

    async def _tool_nearby_mobs(self, args: dict, asker: str) -> dict:
        player = await self._game.check_player(str(args.get("player") or asker))
        if player is None:
            return _fail(f"{args.get('player')!r} is not online")
        result = await self._body.request("nearby", username=player)
        if result["ok"]:
            result["message"] = result["message"].replace(player, self._call(player))
        return result

    async def _tool_give_back_items(self, args: dict, asker: str) -> dict:
        player = await self._game.check_player(str(args.get("player") or asker))
        if player is None:
            return _fail(f"{args.get('player')!r} is not online")
        return await self.give_back(player, item=str(args.get("item") or ""))

    async def give_back(self, player: str, only_valuable: bool = False, item: str = "") -> dict:
        """Move what Steve picked up into the player's free slots (exact copies). Steve keeps
        the sword he earned and anything given to him to keep, unless they ask for that by name.
        only_valuable: the automatic return of tools, weapons, armour and special items, once
        Steve has had them for the grace period (so a thrown gift isn't sent straight back).
        item: just the stacks matching what the player asked for."""
        everything = await self._game.bot_items()
        settled = self._bag.settled(s.item for s in everything)
        self._claim_expected(everything)
        earned = self._quests.steve_mainhand() if self._quests else None
        earned_slot = next((s.slot for s in everything if s.item == earned), None)
        items = [s for s in everything if s.slot != earned_slot]
        if only_valuable:
            items = [s for s in items if (s.special or is_valuable(s.item)) and s.item in settled]
        if item:
            wanted = matching_items(item, items)
            if not wanted:
                if earned and matching_items(item, [s for s in everything if s.slot == earned_slot]):
                    return _fail(f"that {_item(earned)} is Steve's own, earned for the challenges everyone finished")
                carrying = ", ".join(sorted({_item(s.item) for s in items}))
                return _fail(f"Steve doesn't have any {_item(_item_key(item))}"
                             + (f"; he's carrying: {carrying}" if carrying else " and isn't carrying anything"))
            items = wanted
            self._bag.release(s.item for s in wanted)  # asked for by name: even a gift goes back
        else:
            items = [s for s in items if s.item not in self._bag.mine]
        if not items:
            return _fail("Steve isn't carrying anything he picked up (just his own things)")
        free = await self._game.free_slots(player)
        moved, left = [], []
        for s in items:
            name = f"{s.count} {_item(s.item)}" if s.count > 1 else _item(s.item)
            if free and await self._game.move_from_bot(player, s.slot, free[0]):
                free.pop(0)
                moved.append(name)
            else:
                left.append(name)
        who = self._call(player)
        if not moved:
            return _fail(f"{who}'s inventory is full, so Steve couldn't give back: {', '.join(left)}")
        message = f"Steve put these back in {who}'s inventory: {', '.join(moved)}"
        if left:
            message += f". {who}'s inventory got full; Steve still has: {', '.join(left)}"
        return {"ok": True, "message": message}

    async def _tool_take_gift(self, args: dict, asker: str) -> dict:
        """Steve keeps what a player gives him: what they named, or else whatever he just picked up.
        If he hasn't picked it up yet, he keeps the next new thing he picks up within a minute."""
        who = self._call(asker)
        name = str(args.get("item") or "").strip()
        if _item_key(name) in VAGUE:
            name = ""
        items = await self._game.bot_items()
        self._bag.settled(s.item for s in items)
        found = {s.item for s in matching_items(name, items)} - self._bag.mine if name else set()
        new = found or (self._bag.new_since(self._clock() - GIFT_RECENT_S) - self._bag.mine)
        if not new:
            self._bag.expect(name)
            what = f"the {_item(_item_key(name))}" if name else "it"
            return {"ok": True, "message": f"{who} wants to give you (Steve) {what} as a present, but you haven't picked "
                                           f"it up yet. Ask {who} to throw it to you (point at you and press Q); "
                                           "then it's yours to keep."}
        result = self._keep(sorted(new), who)
        if self._errands and (started := await self._errands.got_tool()):
            self._last_move = None  # off on his own now
            result["message"] += (f" With it, you can do the errand you couldn't before, so you've set off: "
                                  f"{started['message']}")
        return result

    def keep(self, items: list[str]) -> None:
        """Steve keeps these as his own (torches or a tool dropped for an errand that waited for them)."""
        self._bag.keep(items)

    def _keep(self, new: list[str], who: str) -> dict:
        self._bag.keep(new)
        message = (f"{who} just gave you (Steve) a present: {', '.join(_item(i) for i in new)}. It belongs to you now "
                   f"and you're keeping it (not {who}). Thank {who}.")
        if any(i.endswith(WEAPON_SUFFIXES) or i in ("mace", "trident") for i in new):
            message += " You always fight with your best weapon, so if it's better than your sword, it's in your hand now."
        return {"ok": True, "message": message}

    def _claim_expected(self, items: list) -> None:
        """A gift was mentioned before it was thrown: keep it (or, failing that, anything new) once it's here."""
        expected = self._bag.expected()
        if not expected:
            return
        name, since = expected
        new = self._bag.new_since(since) - self._bag.mine
        named = {s.item for s in matching_items(name, items)} & new if name else set()
        if named or new:
            self._bag.keep(named or new)
            self._bag.stop_expecting()

    async def _tool_steve_inventory(self, args: dict, asker: str) -> dict:
        items = await self._game.bot_items()
        if not items:
            return {"ok": True, "message": "Steve isn't carrying anything"}
        counts: dict[str, int] = {}
        for s in items:
            counts[s.item] = counts.get(s.item, 0) + s.count
        def name(i: str) -> str:
            return f"{counts[i]} {_item(i)}" if counts[i] > 1 else _item(i)
        own = [name(i) for i in sorted(counts) if i in self._bag.mine or i == (self._quests and self._quests.steve_mainhand())]
        picked = [name(i) for i in sorted(counts) if name(i) not in own]
        parts = []
        if own:
            parts.append("his own things: " + ", ".join(own))
        if picked:
            parts.append("things he picked up (they go back to whoever dropped them): " + ", ".join(picked))
        return {"ok": True, "message": "Steve is carrying " + "; ".join(parts) + ". He holds his best weapon in his hand"}

    # ---- errands ----

    async def _tool_gather(self, args: dict, asker: str, mine: bool = False, here: bool = False) -> dict:
        if self._errands is None:
            return _fail("errands aren't available right now")
        if (player := await self._game.check_player(asker)) is None:
            return _fail("couldn't find the speaker")
        try:
            count = int(args.get("count") or 16)
        except (TypeError, ValueError):
            count = 16
        result = await self._errands.start(player, str(args.get("item", "")), count, str(args.get("deliver") or "me"),
                                           mine=mine, here=here)
        if result["ok"]:
            self._last_move = None  # off on his own: no leash back to anyone
        return result

    async def _tool_mine(self, args: dict, asker: str) -> dict:
        return await self._tool_gather(args, asker, mine=True, here=bool(args.get("here")))

    async def _tool_errand_status(self, args: dict, asker: str) -> dict:
        if self._errands is None:
            return _fail("errands aren't available right now")
        status = self._errands.status()
        if self._builds is not None and (builds := self._builds.status()):
            status = {**status, "message": f"{status['message']}; {builds}"}
        return status

    async def _tool_carry_on_errands(self, args: dict, asker: str) -> dict:
        if self._errands is None:
            return _fail("errands aren't available right now")
        return self._errands.carry_on()

    async def _tool_forget_errands(self, args: dict, asker: str) -> dict:
        if self._errands is None:
            return _fail("errands aren't available right now")
        return self._errands.forget()

    async def _tool_set_storage_chest(self, args: dict, asker: str) -> dict:
        if self._errands is None:
            return _fail("errands aren't available right now")
        if (player := await self._game.check_player(asker)) is None:
            return _fail("couldn't find the speaker")
        return await self._errands.set_storage(player)

    # ---- building ----

    async def _builder(self, asker: str) -> tuple[Builds | None, str | None, dict | None]:
        if self._builds is None:
            return None, None, _fail("building isn't available right now")
        if (player := await self._game.check_player(asker)) is None:
            return None, None, _fail("couldn't find the speaker")
        return self._builds, player, None

    async def _tool_plan_build(self, args: dict, asker: str) -> dict:
        builds, player, failed = await self._builder(asker)
        if failed:
            return failed
        try:
            length, height = int(args.get("length") or 8), int(args.get("height") or 2)
        except (TypeError, ValueError):
            length, height = 8, 2
        return await builds.plan(player, str(args.get("shape") or "wall"), length, height, str(args.get("material") or ""),
                                 way=args.get("way"))

    async def _tool_confirm_build(self, args: dict, asker: str) -> dict:
        builds, player, failed = await self._builder(asker)
        if failed:
            return failed
        result = await builds.confirm(player, now=bool(args.get("now")))
        if result.get("gather"):
            return await self._gather_for(player, result)
        if result["ok"]:
            self._last_move = None  # building: no leash back to anyone until he's done
        return result

    async def _gather_for(self, player: str, need: dict) -> dict:
        """Off to gather a build's missing blocks; he keeps them, and the build carries on when he's back."""
        item, count = need["gather"]
        if self._errands is None:
            return {"ok": True, "message": f"{need['message']}. But errands aren't available right now: the build "
                                           f"waits until someone gives him {count} more"}
        started = await self._errands.start(player, item, count, "build")
        if not started["ok"]:
            return {"ok": True, "message": f"Steve can't go gathering ({started['message']}): the build waits until "
                                           f"someone gives him {count} {item.replace('_', ' ')}"}
        self._last_move = None
        return {"ok": True, "message": f"{need['message']}. {started['message']}"}

    async def _tool_gather_for_build(self, args: dict, asker: str) -> dict:
        builds, player, failed = await self._builder(asker)
        if failed:
            return failed
        need = await builds.gather_first(player)
        return await self._gather_for(player, need) if need.get("gather") else need

    async def _tool_cancel_build(self, args: dict, asker: str) -> dict:
        builds, player, failed = await self._builder(asker)
        return failed or await builds.cancel(player)

    async def _tool_undo_build(self, args: dict, asker: str) -> dict:
        builds, player, failed = await self._builder(asker)
        if failed:
            return failed
        result = await builds.undo(player)
        if result["ok"]:
            self._last_move = None
        return result

    # ---- challenges ----

    async def _challenge_player(self, asker: str) -> str | None:
        return await self._game.check_player(asker) if self._quests else None

    async def _tool_start_challenge(self, args: dict, asker: str) -> dict:
        if (player := await self._challenge_player(asker)) is None:
            return _fail("challenges aren't available right now")
        result = await self._quests.start(player, str(args.get("length", "quick")))
        if result["ok"]:  # Steve comes along to help: scouting, cheering, fending off mobs
            moved = await self._move("follow", {"player": player})
            if moved["ok"]:
                result["message"] += f". Your body is now following {self._call(player)} to help on the quest"
        return result

    # ---- adventures ----

    async def _adventure_player(self, asker: str) -> str | None:
        return await self._game.check_player(asker) if self._adventures else None

    async def _tool_start_adventure(self, args: dict, asker: str) -> dict:
        if (player := await self._adventure_player(asker)) is None:
            return _fail("adventures aren't available right now")
        result = await self._adventures.start(player)
        if result["ok"]:
            moved = await self._move("follow", {"player": player})
            if moved["ok"]:
                result["message"] += f". Your body is now following {self._call(player)} to help"
        return result

    async def _tool_adventure_status(self, args: dict, asker: str) -> dict:
        if (player := await self._adventure_player(asker)) is None:
            return _fail("adventures aren't available right now")
        result = await self._adventures.status(player)
        if not result["ok"] and self._quests and self._quests.challenge_of(player) is not None:
            return await self._quests.check(player)  # "which way now?" on a challenge trip
        if not result["ok"] and self._errands and self._errands.has_work:
            return self._errands.status()  # "what's next?" while he has errands
        return result

    async def _tool_invite_to_adventure(self, args: dict, asker: str) -> dict:
        if (player := await self._adventure_player(asker)) is None:
            return _fail("adventures aren't available right now")
        guest = await self._game.check_player(str(args.get("player", "")))
        if guest is None:
            return _fail(f"{args.get('player')!r} is not online")
        return await self._adventures.invite(player, guest)

    async def _tool_leave_adventure(self, args: dict, asker: str) -> dict:
        if (player := await self._adventure_player(asker)) is None:
            return _fail("adventures aren't available right now")
        return await self._adventures.leave(player)

    async def _tool_check_challenge(self, args: dict, asker: str) -> dict:
        if (player := await self._challenge_player(asker)) is None:
            return _fail("challenges aren't available right now")
        result = await self._quests.check(player)
        if not result["ok"] and self._adventures and self._adventures.step_of(player) is not None:
            return await self._adventures.status(player)  # "how many more do I need?" mid-adventure
        return result

    async def _tool_give_up_challenge(self, args: dict, asker: str) -> dict:
        if (player := await self._challenge_player(asker)) is None:
            return _fail("challenges aren't available right now")
        return await self._quests.give_up(player)

    async def _tool_find_structure(self, args: dict, asker: str) -> dict:
        structure = str(args.get("structure", ""))
        if structure not in STRUCTURES:
            return _fail(f"can't search for {structure!r}")
        return await self._locate(asker, structure.replace("_", " "), STRUCTURES[structure][1],
                                  lambda p: self._find_structure(p, structure))

    async def _find_structure(self, player: str, structure: str) -> Found | None:
        """On a trip to this kind of place, the one they're heading for: the nearest may be one the trip
        passed over (an empty village), and two answers would send them the wrong way."""
        for master in (self._adventures, self._quests):
            if master is not None and (going := master.destination(player, structure)) is not None:
                pos = await self._game.position(player)
                return Found(*going, round(math.dist((pos[0], pos[2]), going))) if pos else None
        return await self._game.locate_structure(player, structure)

    async def _tool_find_biome(self, args: dict, asker: str) -> dict:
        biome = str(args.get("biome", ""))
        if biome not in BIOMES:
            return _fail(f"can't search for {biome!r}")
        return await self._locate(asker, biome.replace("_", " "), BIOMES[biome],
                                  lambda p: self._game.locate_biome(p, biome))

    async def _locate(self, asker: str, what: str, needs_dim: str, locate) -> dict:
        player = await self._game.check_player(asker)
        if player is None:
            return _fail(f"{asker!r} is not online")
        now = time.monotonic()
        if now - self._last_locate.get(player, -LOCATE_COOLDOWN_S) < LOCATE_COOLDOWN_S:
            return _fail("searching too often; wait a few seconds")
        self._last_locate[player] = now
        dim = await self._game.dimension(player)
        if dim != needs_dim:
            return _fail(f"a {what} is only found in {DIMENSION_NAMES[needs_dim]}, "
                         f"and {self._call(player)} is in {DIMENSION_NAMES.get(dim, dim)}")
        found, pos = await locate(player), await self._game.position(player)
        if found is None or pos is None:
            return _fail(f"no {what} anywhere near {self._call(player)}")
        direction = compass(found.x - pos[0], found.z - pos[2])
        if direction == "right here" or found.distance < 16:
            message = f"{self._call(player)} is in a {what} right now"
        else:
            message = f"nearest {what}: {found.distance} blocks {direction} of {self._call(player)}"
        if self._wants_coords:
            message += f". They asked for coordinates, so tell them: x {found.x}, z {found.z}"
        return {"ok": True, "message": message}
