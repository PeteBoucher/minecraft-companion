"""Two model calls per reply: a plain, temperature-0 call decides on actions,
then the persona call phrases Steve's answer. Small models can't reliably
role-play and emit structured tool calls in the same breath: with the persona
loaded, ministral3 writes "come_to Sam" as chat text instead of calling the tool."""

import json
import logging
from pathlib import Path

import yaml
from openai import AsyncOpenAI

from .chat import trim_to_sentence
from .config import Config

log = logging.getLogger(__name__)
PERSONA = (Path(__file__).parent / "persona.md").read_text()


def _conventions() -> str:
    """Our conventions (knowledge/conventions.yaml), so Steve can say why he does things his way."""
    path = Path(__file__).parent / "knowledge" / "conventions.yaml"
    lines = [f"- {c['name']}: {c['what']}" for c in yaml.safe_load(path.read_text())["conventions"]]
    return "\nOur conventions (the way you always do these things; explain them if asked):\n" + "\n".join(lines) + "\n"


PERSONA += _conventions()

DECIDE_PROMPT = (
    "You control Steve, a character on a Minecraft server. Read the latest chat line and pick tools:\n"
    "- Asked to move (come over, come down, follow, stop, wait, stay): come_to, follow or stay.\n"
    "- Asked for help fighting (help me fight, protect us, kill the pillagers, we're under attack): defend. "
    "Never start a challenge or adventure for that.\n"
    "- Asked to open or close a door, trapdoor or gate: use_door.\n"
    "- Asked where to find a place (village, temple, fortress, mineshaft...): find_structure.\n"
    "- Asked where to find a kind of land (cherry grove, desert, jungle...): find_biome.\n"
    "- Asked how to make, craft, smelt, cook or copy something (a bucket, a bed, an armor trim template): how_to_craft. "
    "Asked where to find or get an item, ore or mob drop (diamonds, iron, string...): item_info.\n"
    "- Asked about the time, day or night, how long until dark or morning, the weather, or if there's time to get "
    "somewhere before dark: time_and_weather (with find_structure too if they name a place).\n"
    "- Asked where a player is, or 'where am I' (not the way somewhere): where_is. Asked what a player has, holds or wears: check_inventory.\n"
    "- Asked about mobs, monsters or animals nearby: nearby_mobs.\n"    "- Asked how something in the game works (a mob, block, mechanic or feature) and no other tool fits: look_it_up.\n"
    "- Asks Steve to give them something or whether Steve has an item (their pickaxe, their stuff, 'give me the wheat', "
    "'do you have any wheat?'): give_back_items (with the item if they name one). Not item_info.\n"
    "- Gives Steve something to keep or carry (this sword is for you, keep this, take these, use this to fight): take_gift. "
    "Asked what Steve himself (you) is carrying or holding: steve_inventory.\n"
    "- Asks for a challenge, quest, mission or something to do (but not an adventure): start_challenge (quick unless they want a big or long one). "
    "Asks how their challenge is going, how many more they need, if they're done, or the way to its destination: check_challenge. Wants to quit or skip it: give_up_challenge.\n"
    "- Wants an adventure, a story to play, or to go adventuring together: start_adventure (not start_challenge). "
    "Asks how the adventure is going, what step they're on, or about the way to its destination ('which way now?', "
    "'how far now?', 'are we close yet?'): adventure_status. Wants to add or invite someone to the adventure: invite_to_adventure. "
    "Wants to leave or stop the adventure: leave_adventure.\n"
    "- Sends Steve to gather, dig, chop, collect or fetch a resource for them (get me 20 sand, go dig some dirt, chop some wood): gather. "
    "Asks him to dig a mine or go mining for an ore (dig a mine for iron, go mining for coal): mine. "
    "Asks what Steve is busy doing on his errand or what's in his queue: errand_status. Shows Steve the chest to store things in: set_storage_chest. "
    "Tells Steve to carry on with his errands, or says go ahead / ok / keep going after he stopped one (his mine waiting in his queue): carry_on_errands, never plan_build. Tells him to forget the waiting errands: forget_errands.\n"
    "- Asks Steve to build a wall or a bridge (a bridge has walls; a plain bridge is 1 block wide): plan_build (he describes it and asks first). Says yes to the build he described: "
    "confirm_build; says no: cancel_build; says to gather the blocks for it first: gather_for_build. Asks him to take down what he built: undo_build. Steve can't craft things "
    "for players (torches, tools, beds): say so instead of sending him to gather.\n"
    "The speaker is the name at the start of the line; use them as the player unless they name someone else. "
    "Call as few tools as needed. If the line needs none of these, call no tool and reply with the single word: none"
)


COMPOSE_PROMPT = (
    "You write short, fun, kid-friendly Minecraft adventures for a 10-year-old and their family. "
    "Pick 3 different challenges from the list that fit one little story, in an order that makes sense. "
    "Write a title, an intro, an outro and one story line per step. Every text is one short sentence under 140 "
    "characters, cheerful and gentle: no scary or violent words, no emoji, and don't promise items or rewards. "
    "Stick to how Minecraft really works: each challenge says how it's done in brackets; never invent another way."
)


class Llm:
    def __init__(self, config: Config, client: AsyncOpenAI | None = None, known_players: str = ""):
        self._client = client or AsyncOpenAI(base_url=config.llm_base_url, api_key="local")
        self._model = config.llm_model
        self._persona = PERSONA + (f"\nPlayers you know (call them by these names):\n{known_players}\n" if known_players else "")

    async def decide(self, line: str, tools: list[dict]) -> list[tuple[str, dict]]:
        """Which tool calls (if any) the latest chat line asks for."""
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "system", "content": DECIDE_PROMPT}, {"role": "user", "content": line}],
            tools=tools,
            max_tokens=40,
            temperature=0,
        )
        calls = []
        for call in response.choices[0].message.tool_calls or []:
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append((call.function.name, args if isinstance(args, dict) else {}))
        return calls

    async def compose_adventure(self, choices: dict[str, str]) -> dict | None:
        """The model's own adventure built from challenge keys (key -> title), as raw tool arguments.
        Checked by brain.adventures before anyone sees it."""
        tool = {"type": "function", "function": {
            "name": "make_adventure", "description": "A short kid-friendly Minecraft adventure of 3 steps",
            "parameters": {"type": "object", "required": ["title", "intro", "outro", "steps"], "properties": {
                "title": {"type": "string"}, "intro": {"type": "string"}, "outro": {"type": "string"},
                "steps": {"type": "array", "minItems": 3, "maxItems": 3, "items": {
                    "type": "object", "required": ["challenge", "story"], "properties": {
                        "challenge": {"type": "string", "enum": sorted(choices)}, "story": {"type": "string"}}}}}}}}
        menu = "\n".join(f"- {key}: {title}" for key, title in sorted(choices.items()))
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "system", "content": COMPOSE_PROMPT},
                      {"role": "user", "content": f"Challenges:\n{menu}\nMake a new adventure."}],
            tools=[tool], tool_choice="required", max_tokens=500, temperature=0.9,
        )
        calls = response.choices[0].message.tool_calls or []
        try:
            args = json.loads(calls[0].function.arguments) if calls else None
        except json.JSONDecodeError:
            return None
        return args if isinstance(args, dict) else None

    async def reply(self, history: list[dict], notes: list[str] | None = None, speaker: str = "") -> str:
        """Steve's chat reply, in character.

        This turn's notes (lookups, what the body did) are attached to the last message
        rather than left in history: buried in history, ministral3 ignored them and
        answered "I'd have to check" (about 2 in 10 replies used the facts vs 9 in 10).
        """
        messages = [dict(m) for m in history]
        if notes and messages and messages[-1]["role"] == "user":
            who = speaker or "them"
            messages[-1]["content"] += (
                "\n\n(Notes for your reply: " + " ".join(notes) + f" Answer {who} now, using these notes.)"
            )
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "system", "content": self._persona}, *messages],
            max_tokens=60,
            temperature=0.6,
        )
        choice = response.choices[0]
        text = choice.message.content or ""
        return trim_to_sentence(text) if choice.finish_reason == "length" else text
