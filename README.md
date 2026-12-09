# Minecraft Companion (Steve)

I was playing Minecraft with my son and I wanted a way to make the most of our play time without pausing the action to check the wiki for recipes and lists of coordinates for places we'd discovered in our world. Minecraft Companion was what I came up with: an incarnation of Steve from the world of Minecraft, powered by a local LLM brain.

He gives you hints and tips, helps you fight mobs, and can even make up story-based adventures for multiple players to follow.

Design and roadmap: [PLAN.md](PLAN.md).

![Steve answering "steve where are the ruins?" in a spruce forest: "head 41 blocks north-west, you'll see the gravel hiding treasure like a buried secret! Brush it carefully."](docs/steve-ruins.jpg)

## Server requirements

Steve joins as an ordinary player, so the server needs a little setup first. Back up the world before changing it.

- **Minecraft Java Edition 26.3 on Fabric**, on the same machine as the brain, or at least with its RCON port and server jar reachable. Other versions may work but aren't tested.
- **Mods:**
  - [Fabric API](https://modrinth.com/mod/fabric-api).
  - [ViaFabric](https://modrinth.com/mod/viafabric), [ViaVersion](https://modrinth.com/plugin/viaversion) and [ViaBackwards](https://modrinth.com/plugin/viabackwards): the bot speaks protocol 26.1, and these translate it to 26.3.
  - Optional: [SkinRestorer](https://modrinth.com/mod/skinrestorer) to give Steve the classic Steve skin (see [Steve's skin](#steves-skin)).
  - Optional: [Geyser](https://geysermc.org/) and [Floodgate](https://modrinth.com/mod/floodgate) so Bedrock players (tablets, consoles) can join. Steve handles Floodgate's `.Name` accounts.
- **`server.properties`:**
  - `enable-rcon=true`, an `rcon.password` (the same one as `RCON_PASSWORD` in `.env`) and `rcon.port=25575`. The brain does everything that isn't walking or chatting over RCON.
  - **Online mode: pick one of these.**
    - **Steve has his own Microsoft account (Minecraft Java Edition):** keep `online-mode=true`. In `.env`, set `MC_AUTH=microsoft` and `BOT_NAME` to that account's in-game name. Players still talk to him as "Steve" (`BOT_CALL_NAME`, which defaults to `BOT_NAME`). On first start the body prints a sign-in code; open the link and sign in once. The token is then kept in `body/.auth/` (git-ignored, readable only by you). If the in-game name differs from `BOT_NAME`, the brain uses the real name and logs a warning.
    - **No account for Steve:** set `online-mode=false` (and keep `MC_AUTH=offline`, the default). This has consequences:
      - Anyone could join under any name, so also set `white-list=true` and `enforce-whitelist=true`, run `whitelist add Steve` (and each player, with exact capitalisation), and don't forward the Java port (25565) to the internet. Bedrock players still sign in through Floodgate.
      - Existing Java players get new UUIDs, so they arrive with empty inventories unless their player data is moved over first. See [PLAN.md](PLAN.md#offline-mode--consequences-and-mitigations).
  - Optional: `broadcast-rcon-to-ops=false`. Otherwise ops see a grey "[Rcon: …]" line for every command the brain sends, including his "hrmm" sound.
- **The server jar** for recipes: found under `~/Minecraft_server/versions/`, or set `SERVER_JAR` in `.env`.
- **What the brain changes in the world, all over RCON:**
  - It sets `players_sleeping_percentage` so Steve never blocks skipping the night, and puts it back to 100 when he leaves.
  - It adds scoreboard objectives (`q_…`) to track challenge kills.
  - It gives players their rewards.
  - It teleports Steve and dresses him in the gear he's earned.
  - It feeds him by giving him a moment of Saturation.
- Steve doesn't need to be op.
- `keep_inventory` can be on or off. When it's off, Steve gives directions back to a player's dropped things when they die.

## Run

Needs Docker Desktop with Model Runner (`docker model ls` should show `ai/ministral3`), Node, and uv.

```sh
cp .env.example .env          # once; adjust if needed
cp brain/players.example.json brain/players.json   # once; your players
(cd body && npm install)      # once
uv sync                       # once

# terminal 1 — the bot player
./start-body.sh

# terminal 2 — the brain
./start-brain.sh
```

While working on the code, start either one with `--dev` (`./start-body.sh --dev`, `./start-brain.sh --dev`) to restart it whenever its files change: the body on `body/*.js` (Steve leaves and rejoins the server), the brain on anything in `brain/` (code, persona, knowledge YAML). The brain reconnects to the body by itself, so either can restart on its own. A restarted brain forgets the chat history and who Steve was following; challenges are kept in `data/quests.sqlite`. Both write logs to `logs/` (git-ignored): `brain.log` (chat, tool calls, what Steve said, gestures) and `body.log` (what the bot did: fights, gestures, pointing, getting stuck), with matching timestamps.

In game, say something with "Steve" in it, or `/msg Steve ...`. Things Steve can do:

- Move: "come here", "follow me", "stay". "Come here" and "follow me" both keep him with you until you say "stay" or "wait". He teleports if you're out of sight, if he can't find a path (he never digs or builds), or if he falls more than 32 blocks behind for 8 s (at once if you're 96+ blocks away or in another dimension). He lands beside or behind you, facing you, never on top of you.
- Find places: "is there a village nearby?", "where's a cherry grove?" (direction and distance; ask for "coordinates" to get them).
- Item hints from [brain/knowledge/items.yaml](brain/knowledge/items.yaml): "where do I find diamonds?". Edit that file to add or correct facts.
- Recipes ([brain/recipes.py](brain/recipes.py)): "how do I make a bucket?", "how do I copy an armor trim?", "how do you smelt iron?". Read from the server jar itself (about 1,700 crafting, furnace, stonecutter and smithing recipes for exactly our version; set `SERVER_JAR` in .env if it isn't under `~/Minecraft_server/versions/`). Steve says one sentence and the exact grid is posted after it ("Bucket (crafting table): top: iron ingot, empty, iron ingot | bottom: empty, iron ingot, empty = 1"). Things with many kinds (trim templates, beds) get one answer plus what changes. Brewing and special recipes (fireworks, banner copies) aren't covered.
- Anything else about how the game works ([brain/wiki.py](brain/wiki.py)): "what does a sniffer do?", "how do villagers breed?". Searches minecraft.wiki and gives Steve just the opening sentences plus the few that match the topic, without other editions, version history or changelog pages. Only the topic words are sent; answers are cached in `data/wiki_cache.json`, and items.yaml notes win when they match. Needs internet.
- "where am I?", "where is Sam?", "what am I carrying?"
- Time and weather: "what time is it?", "is it getting dark?", "do we have time to get to the village before dark?", "can we sleep yet?". The body reads the world's clock and weather; the brain turns it into real minutes until dark or morning, how far you can walk before then, whether beds work, and rain or snow for the asker's biome.
- "give me back my pickaxe" / "can I have my stuff back": Steve picks up whatever's dropped near him (players can't stop that), so he moves it all into the asker's free slots as exact copies (damage and enchantments kept). Ask for one thing by name ("give me the wheat", "do you have any bread?"). While following someone he returns tools, weapons and armour on his own after about 30-45 s. He keeps the sword he earned.
- Body language: Steve turns to face whoever chats to him and gives a quick crouch-nod when he's going to answer. If the reply takes over 1.5 s he gives a villager "hrmm" (heard within about 16 blocks). When his answer has a direction in it ("300 blocks south-west") he stops for a moment, snaps round to face that way and swings his arm twice to point, then looks back and carries on. He hops and crouches to celebrate finished challenges, adventure steps and advancements. When the model slips a stage direction into a reply ("*waves*", "(jumps excitedly)", "Steve nods."), chat never shows it, but the first recognisable one becomes a gesture: waves → arm swings, nods/bows → crouch nod, jumps/cheers/dances → hops, shrugs/scratches head → "hrmm" (logged as "stage direction -> …"). Pointing at a real direction and celebrations take priority. No gestures mid-fight; while walking the pathfinder decides where he looks.
- Archaeology: if a player breaks suspicious gravel or sand (which destroys the treasure), or an uncovered one is near the player Steve follows, he tells them to use a brush, with the recipe if they don't have one (feather, copper ingot, stick). At most one tip per dig site every 10 minutes, and 3 minutes' peace after a "you broke one" warning. "How do I make a brush?" is in items.yaml.
- Staying alive: Steve swims (holds jump in water and lava) and teleports back to his player if he's running out of air. A secret snack stash (a moment of Saturation over RCON, never anyone's food) keeps him at 18+ food so he heals like a player. At 4 hearts he stops fighting and stays by his player until he's back to 7 hearts, and he says so. He can still die: he respawns at world spawn with his gear (keep_inventory), the leash teleports him back, and he makes a joke about it.
- Gifts: throw Steve something (point at him, press Q) and say "this sword is for you", "keep this" or "hold these torches for me", before or after throwing it. He keeps gifts instead of handing them back (kept in `data/steve_keeps.json`) until someone asks for that item by name. "What are you carrying?" lists his own things and what he picked up. He always holds the best weapon he has (netherite > diamond > iron > copper > stone > gold > wood swords, then axes, mace, trident), so a better sword you give him is the one he fights with.
- Challenges: "give me a quest" (quick), "give me a big challenge" (long), "how's my quest going?", "skip this quest". One at a time per player; Steve notices within about 5 s when it's done and gives a small reward (at most 3 rewarded challenges per player per day). When a challenge starts Steve follows that player to help: he fights off hostile mobs near them (within 10 blocks, 16 for skeletons and other archers; not creepers, endermen or piglins, and not the mobs their challenge is about), cheers progress, and if they make no progress for a minute he scouts for what they need (open-to-air ores, trees, animals) and walks over to show them, at most twice without progress, then he rests for 10 minutes. Once they hold enough ingredients for something they craft or smelt (`made_from` in quests.yaml), he stops scouting and reminds them how to finish. Steve upgrades his own armour and sword after the 1st, 2nd and 3rd challenge anyone completes. Challenges, rewards and Steve's gear are in [brain/knowledge/quests.yaml](brain/knowledge/quests.yaml); progress is kept in `data/quests.sqlite` (git-ignored).
- Adventures: "let's go on an adventure", "add Sam to our adventure", "what step are we on?", "I want to stop the adventure". A story in 3 steps built from challenge kinds, for a party: kills and fish add up across the party, and one member holding the items or reaching the place is enough. Story and step details are posted word for word. Everyone gets one bigger reward at the end (one rewarded adventure per player per day, separate from challenge rewards); offline members get theirs when they come back. Adventures run alongside challenges. Hand-written ones are in [brain/knowledge/adventures.yaml](brain/knowledge/adventures.yaml); about half the time Steve uses one the model made up instead (written in the background beforehand, checked for length, plain text and unsuitable words, and thrown away if anything is off). The model's story lines can still get a detail wrong, but the Goal and Tip posted with each step come from the YAML.
- Doors: "close the door", "open the gate": the nearest wooden door, trapdoor or fence gate within 8 blocks.
- Speaks up on his own ([brain/reactions.py](brain/reactions.py)), one thing at a time with gaps so he isn't chatty. Deaths, low health and advancements reach players anywhere; weather, nightfall, biomes, structures and the Nether or End only come up for players within 32 blocks of Steve:
  - comforts players who die, with directions to their dropped things when `keep_inventory` is off;
  - warns about low health (3 hearts), nightfall and thunderstorms;
  - celebrates advancements and trips to the Nether or the End;
  - notices rain or snow starting, players walking into a new biome (not rivers or beaches, and not the same one twice in 30 min);
  - points out structures within ~100 blocks that someone hasn't been near yet: villages, temples, shipwrecks, ruined portals, outposts and more, with a warning for dangerous ones. Ones already mentioned are kept in `data/seen_structures.json`.

Players and the names Steve uses for them: copy [brain/players.example.json](brain/players.example.json) to `brain/players.json` (git-ignored) and put in your players' account names (Bedrock ones keep Floodgate's leading dot), what Steve should call them, and anything he should know ("10 years old" keeps him kid-friendly). Without it Steve uses account names.
The brain needs RCON (`RCON_PASSWORD` in `.env`). On every spawn it clears the infinite Resistance, Saturation and Fire Resistance older versions gave Steve, so he takes damage like a player.

## Test

```sh
uv run pytest
```

## Steve's skin

In offline mode the game gives Steve a default skin picked from his offline UUID (not the classic Steve). The server runs the [SkinRestorer](https://modrinth.com/mod/skinrestorer) mod to fix that:

- Config: `~/Minecraft_server/config/skinrestorer/config.json`. Changed from defaults: `command.permissionLevel: 2` (only ops change skins), `join.skipRefreshProviders: ["web"]`, and `providers.mineskin.apiKey` (copy `MINESKIN_API_KEY` from `.env`).
- One-time, with Steve online, as op or over RCON:
  `skin set web classic "http://textures.minecraft.net/texture/31f477eb1a7beee631c2ca64d06f8f68fa93a3386d04452ab27f43acdf1b60cb" Steve`
  That URL is Mojang's copy of the classic Steve skin (checked pixel-identical to `wide/steve.png` in the 26.3 client jar). The skin is saved in the world.
- Status 2026-12-02: applied with `http://textures.minecraft.net/texture/8d3aa5749590a69a3e293a849c7c1be4549e5795322965950d03e5432eedc14f`: the classic skin with one shoe-sole pixel changed by one colour step (40,40,40 to 40,40,41), uploaded to MineSkin as a new image. MineSkin never finishes the exact classic texture (the request times out, which SkinRestorer reports as "Expected a JsonObject but was JsonPrimitive"), and the "2 pixels off" copy used before had white pupils: that's Herobrine, not Steve. Check which pixels differ before using a lookalike.

## Gotchas

- **RCON: one packet per TCP read.** The server drops the connection if a second packet arrives in the same read, so `brain/rcon.py` only sends its end-of-response sentinel after the first response packet.
- **Biomes come from RCON**, not the bot's chunks: through the Via mods mineflayer sees biome ids without names. `Game.biome` tests the last known biome with `execute if biome` and scans all 67 only when that fails.
- **Status effects are saved with the player.** Infinite effects given over RCON survive relogs and restarts, so removing one from the code isn't enough: `make_bot_mortal` clears them.
- **Mineflayer is pinned to a GitHub commit**, not a release. Minecraft 26.3 kicks clients that don't send `tick_end` each tick ("Invalid move player packet"); the fix (PrismarineJS/mineflayer#4137) isn't in a release yet. See issue #4189. Move back to a release once one includes it.
- The bot speaks protocol 26.1; ViaFabric + ViaVersion + ViaBackwards on the server translate to 26.3.
- **Offline-mode whitelist:** `whitelist add Name` stores the name as typed and offline UUIDs depend on exact case. Use the exact in-game capitalisation.
- Mistral chat templates reject two consecutive messages from the same role; `History.messages()` merges them.
- Server backup taken before the offline-mode switch: `~/Minecraft_server/backups/pre-companion-20261201-100736`.

## Disclaimer

Minecraft-companion is an unofficial companion bot. It is not approved by or associated with Mojang or Microsoft. "Minecraft" is a trademark of Mojang Synergies AB.
