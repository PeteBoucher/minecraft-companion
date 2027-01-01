"""Steve's brain: listens to the body, decides when to speak, asks the LLM what to say."""

import asyncio
import json
import logging
import re
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .chat import History, clean_reply, drop_made_up_coords, gesture_in, is_addressed, pointing_at, split_reply
from .config import Config
from .game import BORROWED_FILE, Game, sleep_percentage
from .bag import Bag
from .knowledge import Knowledge
from .link import BodyLink
from .llm import Llm
from .adventures import AdventureBook, AdventureMaster, AdventureStore
from .buddy import Buddy
from .builds import BuildStore, Builds, answer, asked_way, bridge_shape, carry_on_answer
from .errands import ErrandStore, Errands, GatherBook
from .players import Roster
from .quests import DEFAULT_DB, Event, QuestBook, QuestMaster, QuestStore
from .rcon import Rcon
from .rest import Rest
from .reactions import Reaction, Reactions
from .recipes import Recipes
from .wiki import Wiki
from .tools import Toolbox, tool_schemas
from .trips import Trips

log = logging.getLogger("brain")
PLAYER_COOLDOWN_S = 3.0
BODY_TOOLS = {"come_to", "follow", "stay", "use_door"}
ERRAND_TOOLS = {"gather", "mine", "errand_status", "set_storage_chest", "carry_on_errands", "forget_errands"}
BUILD_TOOLS = {"plan_build", "confirm_build", "cancel_build", "gather_for_build", "undo_build"}
CHALLENGE_TOOLS = {"start_challenge", "check_challenge", "give_up_challenge",
                   "start_adventure", "adventure_status", "invite_to_adventure", "leave_adventure"}
STARTS_HELPING = {"start_challenge", "start_adventure"}  # Steve follows the asker and scouts for them
# How Steve should use a challenge note; without this he got vague ("let's go zombie hunting!").
# The exact details go out as a fixed line after Steve's reply (the 8B model garbled them),
# so Steve only has to react.
CHALLENGE_HOW = {
    ("start_challenge", True): "The exact quest and tip are posted right after your reply, so just hype it up in one short sentence without repeating the details.",
    ("check_challenge", True): "The exact progress is posted right after your reply, so just cheer them on in one short sentence.",
    ("start_adventure", True): "The exact story and first step are posted right after your reply, so just get everyone excited in one short sentence without repeating them.",
    ("adventure_status", True): "The exact step and progress are posted right after your reply, so just cheer them on in one short sentence.",
    ("invite_to_adventure", True): "Welcome the new adventurer in one short sentence.",
}
ADVENTURE_HOW = ("The exact adventure details are posted right after your reply, so react in one short, excited sentence "
                 "without repeating them.")
PROGRESS_HOW = "Cheer them on in one short sentence, saying the numbers or distance exactly."
DETOUR_HOW = ("The exact new direction and distance are posted right after your reply, so just say in one short, excited "
              "sentence that you found a closer one, without numbers or directions.")
DONE_HOW = ("The exact quest and reward are posted right after your reply, so just celebrate in one short sentence; "
            "if you got new gear, show it off.")
ERRAND_HOW = ("Say only what the errand note says, in one or two short sentences. Don't make up where he's going, "
              "what he found or saw, or plans to look somewhere else: he does nothing more unless a player asks.")
RECIPE_HOW = ("The exact recipe is posted in chat right after your reply, so don't spell out the grid: say one "
              "short, excited sentence (the key idea, like 'you need the template you already have').")
HMM_AFTER_S = 1.5  # a reply taking longer than this gets a thoughtful villager "hrmm"
HMM_GAP_S = 5.0  # never two "hrmm"s this close together
CELEBRATE = {"done", "adventure"}  # announcements Steve hops about for
BED_POLL_S = 1  # the night skips ~5 s after the players lie down: Steve has to notice well before
WORLD_POLL_S = 5  # how often Steve looks around for things to react to (health, biome, structures)
BODY_REACTIONS = {"death", "advancement", "weather", "dusk", "hurt", "dig_site", "crater", "all_clear"}
QUEST_POLL_S = 5  # how often active challenges are checked (cheap RCON reads), so Steve notices quickly when one is done
REMIX_EVERY_S = 120  # how often the brain checks a made-up adventure is ready (making one takes ~10 s of model time)
RESYNC_S = 60  # re-read the online list in case a join/leave event was missed
WANTS_COORDS = re.compile(r"\bco-?ord|\bexact|\bx\b.*\bz\b", re.IGNORECASE)


async def run() -> None:
    config = Config()
    link = BodyLink(config.body_host, config.body_port)
    roster = Roster.load()
    llm = Llm(config, known_players=roster.describe())
    game = Game(Rcon(config.rcon_host, config.rcon_port, config.rcon_password), config.bot_name,
                borrowed_file=BORROWED_FILE)
    knowledge = Knowledge.load()
    tools = tool_schemas(knowledge)
    quest_book = QuestBook.load()
    trips = Trips(game, DEFAULT_DB)
    quests = QuestMaster(quest_book, QuestStore(), game, call=roster.call, trips=trips)
    adventures = AdventureMaster(AdventureBook.load(quest_book.challenges), AdventureStore(), game, call=roster.call,
                                 compose=llm.compose_adventure, trips=trips)
    gather_book = GatherBook.load()
    errands = Errands(gather_book, ErrandStore(), link, game, call=roster.call)
    builds = Builds(BuildStore(), link, game, call=roster.call, can_gather=lambda item: gather_book.find(item) is not None,
                    storage=errands.storage_chest, errand_out=lambda: errands.current is not None)
    toolbox = Toolbox(link, game, knowledge, call=roster.call, quests=quests, adventures=adventures, bag=Bag(),
                      recipes=Recipes.load(), wiki=Wiki(), errands=errands, builds=builds)
    builds.connect(come_to=lambda player: toolbox.run("come_to", {"player": player}, player))
    errands.build_with(builds.gathered)
    errands.connect(come_to=lambda player: toolbox.run("come_to", {"player": player}, player),
                    give_back=toolbox.give_back, keep=toolbox.keep)
    buddy = Buddy(quests, link, game, toolbox.following, call=roster.call, give_back=toolbox.give_back,
                  adventures=adventures)
    history = History()
    speaking = asyncio.Lock()
    background: set[asyncio.Task] = set()  # fire-and-forget gestures, kept so they aren't garbage-collected
    last_answered: dict[str, float] = {}
    last_spoke = [float("-inf")]
    rest = Rest(game, link, busy=lambda: errands.busy or builds.busy, release=lambda: sync_players())

    def passed_over(players: list[str], structure: str, x: int, z: int) -> bool:
        return trips.passed_over(structure, x, z, [master.destination(p, structure)
                                                   for p in players for master in (quests, adventures)])
    reactions = Reactions(game, call=roster.call, last_spoke=lambda: last_spoke[0], passed_over=passed_over)

    def gesture(kind: str, **params) -> None:
        """Body language, fire and forget: it must never hold up what Steve says."""
        log.info("gesture %s %s", kind, params or "")
        async def send() -> None:
            try:
                await link.request("gesture", kind=kind, **params)
            except Exception:
                log.debug("gesture %s failed", kind, exc_info=True)
        task = asyncio.create_task(send())
        background.add(task)
        task.add_done_callback(background.discard)

    last_hmm = [float("-inf")]

    async def hmm() -> None:
        if time.monotonic() - last_hmm[0] >= HMM_GAP_S:
            last_hmm[0] = time.monotonic()
            await game.hmm()

    async def hmm_later() -> None:
        await asyncio.sleep(HMM_AFTER_S)
        await hmm()

    def act_out(raw: str, then: tuple[str, dict] | None, face: str | None) -> None:
        """Body language after a reply: what the brain asked for (pointing the way, celebrating),
        otherwise the model's own stage direction ("*waves*"), which chat never shows."""
        staged = gesture_in(raw)
        if staged:
            log.info("stage direction -> %s", staged)
        kind, params = then or (staged, {})
        if kind == "point" and "direction" not in params:
            kind = "wave"  # pointing at nothing in particular
        if kind == "hmm":
            task = asyncio.create_task(hmm())
            background.add(task)
            task.add_done_callback(background.discard)
        elif kind:
            if face and kind in ("wave", "point"):
                params = {"username": face, **params}
            gesture(kind, **params)

    async def respond(asker: str, line: str, whisper_to: str | None = None) -> None:
        gesture("nod")  # "got it", while the model thinks
        thinking = asyncio.create_task(hmm_later())
        async with speaking:
            try:
                notes: list[str] = []  # this turn's facts, handed to the persona with the question
                exact: list[str] = []  # fixed lines posted after Steve's reply (challenge details)
                plain_results: list[dict] = []
                said = line.split(": ", 1)[-1]
                if builds.waiting_for_yes(asker) and (yes_or_no := answer(said)):  # no need to ask the model
                    chosen = [("confirm_build", {"now": True}) if yes_or_no == "build_now" else (yes_or_no, {})]
                elif builds.waiting_for_blocks(asker) and (go := carry_on_answer(said)):  # "ok start the wall"
                    chosen = [(go, {})]
                else:
                    chosen = await llm.decide(line, tools)
                for name, args in chosen:
                    if name == "plan_build":  # "a plain bridge": the model doesn't always say so
                        args["shape"] = bridge_shape(said, str(args.get("shape") or "wall"))
                        args["way"] = asked_way(said)  # "a bridge to the north", else the way they face
                    if isinstance(args.get("player"), str):
                        args["player"] = roster.resolve(args["player"])
                        if name in BODY_TOOLS and args["player"] not in humans and not roster.knows(args["player"]):
                            args["player"] = asker  # a typo like "follow mw steve": they meant themselves
                    result = await toolbox.run(name, args, asker, wants_coords=bool(WANTS_COORDS.search(line)))
                    if name in BUILD_TOOLS and result.get("plain"):
                        plain_results.append(result)
                    log.info("tool %s(%s) -> %s", name, args, result)
                    if name in STARTS_HELPING and result["ok"]:
                        buddy.started(asker)
                    if name in BODY_TOOLS:
                        outcome = "done" if result["ok"] else "FAILED"
                        notes.append(f"Your body: {name} {outcome}, {result['message']}.")
                    elif name in BUILD_TOOLS:
                        notes.append(f"Building: {'' if result['ok'] else 'FAILED, '}{result['message']}. {ERRAND_HOW}")
                        if result.get("say"):  # his question, word for word
                            exact.append(result["say"])
                    elif name in ERRAND_TOOLS:
                        notes.append(f"Errand: {'' if result['ok'] else 'FAILED, '}{result['message']}. {ERRAND_HOW}")
                    elif name in CHALLENGE_TOOLS:
                        notes.append(f"Challenge: {result['message']}. {CHALLENGE_HOW.get((name, result['ok']), '')}")
                        say_lines = result.get("say") or []
                        exact.extend([say_lines] if isinstance(say_lines, str) else say_lines)
                    elif name == "how_to_craft" and result.get("say"):
                        notes.append(f"Looked up: {result['message']}. {RECIPE_HOW}")
                        exact.extend(result["say"])
                    elif result["ok"]:
                        notes.append(f"Looked up: {result['message']}.")
                    else:
                        notes.append(f"Lookup didn't work: {result['message']}.")
                # Routine build news is said word for word, without the model's take on it.
                plain = bool(chosen) and all(r.get("plain") for r in plain_results) and len(plain_results) == len(chosen)
                raw = "" if plain else await llm.reply(history.messages(), notes, roster.call(asker))
                raw = drop_made_up_coords(raw, " ".join(notes))
                for note in notes:  # keep them for later turns, in the asker's turn
                    history.lookup(note)
            except Exception:
                log.exception("LLM call failed")
                return
            finally:
                thinking.cancel()
            direction = pointing_at(" ".join(notes))
            await say(raw, whisper_to, exact, then=("point", {"direction": direction}) if direction else None, face=asker)

    async def say(raw: str, whisper_to: str | None = None, exact: list[str] | None = None,
                  then: tuple[str, dict] | None = None, face: str | None = None) -> None:
        """Post Steve's reply (and any exact lines), then the gesture that goes with it."""
        log.debug("raw reply: %r", raw)
        spoken = split_reply(roster.fix_names(clean_reply(raw)))
        chunks = spoken + [line[:250] for text in exact or [] for line in text.split("\n") if line]
        if not chunks:
            return
        # Remember only what players actually saw, minus the fixed quest lines: seeing those in
        # history, the model started copying them ("New quest for Alex: complete!").
        history.steve_said(" ".join(spoken) or "(posted the details)")
        log.info("Steve said: %s", " | ".join(chunks))
        last_spoke[0] = time.monotonic()
        for chunk in chunks:
            if whisper_to:
                await link.whisper(whisper_to, chunk)
            else:
                await link.chat(chunk)
            await asyncio.sleep(0.6)
        act_out(raw, then, face)  # after the words are up, so "south-east!" and the point land together

    async def announce(event: Event) -> None:
        """Steve speaks up unprompted: a challenge done, progress to cheer, or something he spotted."""
        who = roster.call(event.player)
        happened, how, fallback = {
            "done": (f"{who} just finished their challenge", DONE_HOW, f"Woohoo, {who} did it!"),
            "progress": (f"{who} made progress on their challenge", PROGRESS_HOW, f"Keep going, {who}!"),
            "detour": (f"Steve found somewhere closer for {who}'s trip", DETOUR_HOW, f"Change of plan, {who}!"),
            "hint": (f"Steve spotted something for {who}'s challenge", "", ""),
            "returned": (f"Steve gave {who} something he picked up (something they dropped, or loot a mob dropped)",
                         "Tell them in one short sentence what you gave them; don't say whose it was.",
                         f"Here, {who}, this is for you!"),
            "adventure": (f"{who}'s adventure moved on", ADVENTURE_HOW, "Onward, adventurers!"),
            "errand": (f"News about Steve's errand for {who}", ERRAND_HOW, f"Errand news, {who}!"),  # done, or the next one starting
            "build": (f"News about what Steve was building for {who}", ERRAND_HOW, f"All done, {who}!"),
        }[event.kind]
        label = {"returned": "Items", "adventure": "Adventure", "errand": "Errand", "build": "Building"}.get(event.kind, "Challenge")
        async with speaking:
            history.note(happened)
            try:
                raw = "" if event.plain and event.say else \
                    await llm.reply(history.messages(), [f"{label}: {event.message} {how}".strip()], who)
            except Exception:
                log.exception("LLM call failed")
                raw = fallback
            history.lookup(f"{label}: {event.message}")
            await say(raw, exact=[event.say] if event.say else [],
                      then=("celebrate", {}) if event.kind in CELEBRATE else None, face=event.player)

    async def react(reaction: Reaction) -> None:
        """Steve speaks up about something that just happened in the world."""
        who = roster.call(reaction.player) if reaction.player else "everyone"
        if reaction.canned:  # urgent and fixed: don't wait for the model or for Steve to finish talking
            history.note(reaction.fact)
            await say(reaction.say, face=reaction.player or None)
            return
        async with speaking:
            history.note(reaction.fact)
            try:
                raw = await llm.reply(history.messages(), [f"Just now: {reaction.fact}. {reaction.how}"], who)
            except Exception:
                log.exception("LLM call failed")
                raw = ""
            await say(raw, exact=[reaction.say] if reaction.say else [],
                      then=(reaction.gesture, {}) if reaction.gesture else None, face=reaction.player or None)

    async def watch_world() -> None:
        while True:
            await asyncio.sleep(WORLD_POLL_S)
            try:
                await rest.tick()
            except Exception:
                log.exception("presence check failed")
            if not rest.present:
                continue  # logged off: nothing to look after
            try:
                caught_up = await toolbox.keep_up()
                if caught_up:
                    log.info("leash -> %s", caught_up)
                if await game.feed_bot():
                    log.info("Steve had a snack")
                for started in ([] if builds.busy else await errands.tick()):  # the queue waits for a build
                    log.info("errand: %s", started.message)
                    await announce(started)
                for resumed in ([] if errands.busy else await builds.tick()):  # a build that waited for blocks
                    log.info("build: %s", resumed.message)
                    await announce(resumed)
            except Exception:
                log.exception("leash check failed")
            try:
                for reaction in await reactions.tick(set(humans)):
                    log.info("reaction: %s", reaction.fact)
                    await react(reaction)
            except Exception:
                log.exception("world check failed")

    async def watch_beds() -> None:
        while True:
            await asyncio.sleep(BED_POLL_S)
            try:
                for line in await rest.bedtime():
                    await say("", exact=[line])
            except Exception:
                log.exception("bedtime check failed")

    async def keep_remix_ready() -> None:
        await asyncio.sleep(30)  # let startup settle first
        while True:
            await adventures.prepare()
            await asyncio.sleep(REMIX_EVERY_S)

    async def watch_quests() -> None:
        while True:
            await asyncio.sleep(QUEST_POLL_S)
            await game.release_leftovers()
            try:
                for event in await buddy.tick(set(humans)):
                    log.info("challenge %s: %s", event.kind, event.message)
                    await announce(event)
            except Exception:
                log.exception("challenge check failed")

    async def finish_build(event: dict) -> None:
        try:
            for done in await builds.on_body(event):
                log.info("build: %s", done.message)
                await announce(done)
        except Exception:
            log.exception("finishing the build failed")

    async def finish_errand(event: dict) -> None:
        try:
            for done in await errands.on_body(event):
                log.info("errand: %s", done.message)
                await announce(done)
        except Exception:
            log.exception("finishing the errand failed")

    async def body_ready() -> None:
        """A body already in the world never says it spawned: ask it (only the brain restarted)."""
        try:
            world = await link.request("world")
        except Exception:
            return
        if world.get("ok") and world.get("ready"):
            errands.spawned()

    async def setup_quests() -> None:
        try:
            await quests.setup()
            await adventures.setup()
        except Exception:
            log.exception("could not set up challenges over RCON")

    humans: set[str] = set()

    async def sync_players() -> None:
        """Refresh who's online and keep night-skipping working with Steve awake (spectators
        can't sleep and the server doesn't wait for them, so they're left out of the count)."""
        try:
            online = await game.online()
            humans.clear()
            humans.update(p for p in online if p.lower() != config.bot_name.lower())
            if rest.holding:
                return  # the night is waiting for Steve to get into bed; rest sets it back after
            sleepers = [p for p in humans if not await game.spectating(p)]
            await game.set_sleep_percentage(sleep_percentage(len(sleepers)))
        except Exception:
            log.exception("could not sync players over RCON")

    async def resync_forever() -> None:
        while True:
            await asyncio.sleep(RESYNC_S)
            await sync_players()

    asyncio.create_task(resync_forever())
    asyncio.create_task(watch_quests())
    asyncio.create_task(watch_world())
    asyncio.create_task(watch_beds())
    asyncio.create_task(keep_remix_ready())

    async for event in link.events():
        kind = event.get("type")
        user = event.get("username", "")
        if kind == "link_up":
            builds.lost()  # a body restart forgets the build it was on
            errands.lost()  # ...and the errand: the next one in the queue can start
            asyncio.create_task(body_ready())  # the body may have been in the world all along (a brain restart)
            asyncio.create_task(sync_players())
            asyncio.create_task(make_mortal(game))
            asyncio.create_task(setup_quests())
            continue
        if kind in ("chat", "whisper"):
            message = event.get("message", "")
            log.info("%s <%s> %s", kind, user, message)
            history.player_said(roster.call(user), message)
            only_human = humans == {user}  # alone with Steve: everything they say is for him
            addressed = kind == "whisper" or only_human or is_addressed(message, config.bot_name)
            now = time.monotonic()
            if addressed and now - last_answered.get(user, 0) >= PLAYER_COOLDOWN_S:
                last_answered[user] = now
                asyncio.create_task(respond(user, f"{user}: {message}", user if kind == "whisper" else None))
        elif kind == "build_done":
            log.info("%s: %s", kind, {k: (len(v) if isinstance(v, list) else v) for k, v in event.items() if k != "type"})
            asyncio.create_task(finish_build(event))
        elif kind in ("errand_progress", "errand_done"):
            log.info("%s: %s", kind, {k: v for k, v in event.items() if k != "type"})
            asyncio.create_task(finish_errand(event))
        elif kind in BODY_REACTIONS:
            log.info("%s: %s", kind, {k: v for k, v in event.items() if k != "type"})
            reactions.on_body(event)
        elif kind == "player_joined":
            history.note(f"{roster.call(user)} joined the game")
            asyncio.create_task(sync_players())
        elif kind == "player_left":
            history.note(f"{roster.call(user)} left the game")
            asyncio.create_task(sync_players())
        elif kind == "disconnected":
            asyncio.create_task(reset_sleep(game))
        elif kind == "goal_reached":
            history.note("Steve arrived where he was walking to")
        elif kind == "path_failed" and not errands.busy and not builds.busy:  # out working he finds his own way
            asyncio.create_task(recover_path(toolbox, link, history))
        elif kind == "spawn":
            log.info("body %s as %s", "respawned" if event.get("respawn") else "spawned", user)
            errands.spawned()
            asyncio.create_task(make_mortal(game))
            asyncio.create_task(setup_quests())  # re-dress Steve in his earned gear
            asyncio.create_task(sync_players())


async def recover_path(toolbox: Toolbox, link: BodyLink, history: History) -> None:
    try:
        result = await toolbox.recover_path()
    except Exception:
        log.exception("path recovery failed")
        result = {"ok": False, "message": "error"}
    log.info("path failed; recovery -> %s", result)
    if result["ok"]:
        history.note(f"Steve {result['message']}")
    else:
        history.note("Steve could not find a way to walk there")
        await link.chat("Hmm, I can't find a way over there. Can you come closer?")


async def reset_sleep(game: Game) -> None:
    """Steve left the world: back to the default (everyone must sleep)."""
    try:
        await game.set_sleep_percentage(100)
    except Exception:
        log.warning("could not reset players_sleeping_percentage (server probably stopping)")


async def make_mortal(game: Game) -> None:
    try:
        await game.make_bot_mortal()
    except Exception:
        log.exception("could not reach Steve over RCON (is RCON enabled and RCON_PASSWORD set?)")


LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "brain.log"


def main() -> None:
    LOG_FILE.parent.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            # a file too, so a play session can be reviewed afterwards (which tools ran, what they returned)
            RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8"),
        ],
    )
    for noisy in ("httpx", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    asyncio.run(run())


if __name__ == "__main__":
    main()
