// The brain's commands, and what the body sends back.
//
// Link protocol: newline-delimited JSON over TCP on BODY_HOST:BODY_PORT.
//   body -> brain: {type: "spawn" | "chat" | "whisper" | "player_joined" | "player_left" | "disconnected", ...}
//                  {type: "death", username, text} from the server's death message
//                  {type: "advancement", username, title, kind: "task" | "goal" | "challenge"}
//                  {type: "weather", raining, thunder} when either changes
//                  {type: "dusk", dimension} once each evening, as the sun sets
//   brain -> body: {cmd: "chat", text} | {cmd: "whisper", username, text}
//                  {id, cmd: "come_to" | "follow" | "nearby", username} | {id, cmd: "stay"}
//                  {id, cmd: "scout", blocks: [names], mobs: [names], radius} -> nearest one as `found`
//                  {id, cmd: "show", x, y, z, username} walk over to a find, wait for the player, then follow again
//                  {id, cmd: "defend", username} help them fight: every hostile mob within 32 blocks of them,
//                    until it's quiet for 10 s; then {type: "all_clear", username, left} (left: ones he couldn't reach)
//                  {id, cmd: "guard", spare: [mob names]} mobs Steve leaves alone (the player's defeat challenge)
//                  {id, cmd: "sleep"} into the nearest free bed (the players went to bed) -> {ok, bed} or
//                    {ok: false, reason: busy | no_bed | far | monsters | not_night | error}; {id, cmd: "wake"} get up
//                  {id, cmd: "leave"} log off (everyone's gone) and stay off; {id, cmd: "join"} log on again
//                  {id, cmd: "world"} -> time (ticks into the day, 0-23999), raining, thunder, dimension
//                  {id, cmd: "door", action: "open" | "close"} the nearest door, trapdoor or gate (walks over if needed)
//                  {id, cmd: "gesture", kind: "nod" | "wave" | "point" | "celebrate", direction?, username?}
//                  {id, cmd: "gather", item, items?: [names], blocks: [names], count, how: "surface" | "face" | "tree" | "cave",
//                    protect: [{x, y, z, r}]} start an errand: dig the nearest blocks he can reach without leaving
//                    a pit (see diggable), or fell whole trees, until he has `count` more of `items` (default [item]). Answers at once; then
//                    {type: "errand_progress", item, got, want} and finally {type: "errand_done", reason, item, got, want}
//                    (+ trees, planted, unplanted for trees)
//                    (reason: done | none_left | need_tool (+block) | hurt | full | night | dark | died | stopped | error)
//                  {id, cmd: "mine", item, items?, y, way?, here?, count, protect} back to his own mine for that
//                    level if one is near, else a new one: a staircase down from where he is (the way he faces, or
//                    `way`) to y, a corridor along it with side tunnels on three levels, a chest room for the stone
//                    he digs, torches on the left, and back up. Stops at water, lava, caves or anything built.
//                    -> {ok, old?} or {ok: false, reason: busy | full | built | spawn | ground | deep}; then
//                    {type: "errand_done", mine: true, reason, item, got, want, depth, steps, tunnel, walked, sealed,
//                    found, block?, start, stored, room, out, branches, ended}
//                    (reason: done | tunnel_end | dead_end | water | lava | cave | drop | built | blocked | spawn |
//                    refused | treasure | stuck | blocked_mine | lost_branch | far | need_tool | hurt | full | no_chest |
//                    no_room | store_full | dark | too_far | unloaded | stopped | error)
//                  {id, cmd: "stop_work"} end the errand (so does any move command)
//                  {id, cmd: "deposit", x, y, z, items: [names], limit?: {name: n}} walk to that chest and put those
//                    items in (no more than n of a limited one); reason "far" if it's not near him
//                  {id, cmd: "withdraw", x, y, z, item, count} walk to that chest and take up to `count` of `item`
//                    (blocks for a build) -> {took}; reason "far" if it's not near him
//                  {id, cmd: "look_target", username} -> the chest or barrel the player is looking at, as `block`
//                  {id, cmd: "craft", items: [names], x?, y?, z?} walk to a crafting table (that one, or the
//                    nearest) and make the first of these he can, crafting the parts too (logs -> planks -> sticks)
//                    -> {ok, item} or {ok: false, reason: no_table | far | missing, table?}
//                  {id, cmd: "make", item, from, count} make at least count of item (wall blocks) from `from` at
//                    the nearest stonecutter (any number), else crafting table (in batches)
//                    -> {ok, made, at} or {ok: false, reason: no_table | far | missing}
//                  {id, cmd: "plan_build", shape: "wall" | "bridge" | "walled_bridge", username, length, height} ->
//                    the blocks it would take, from just in front of the player, the way they face: {way, cells, blocked}
//                    (a walled bridge's cells are [x, y, z, null, role], and workstation: where he'd make the walls)
//                  {id, cmd: "build", item, cells} place them (only into empty space); answers at once, then
//                    {type: "build_done", reason, placed: [cells], left}
//                  {id, cmd: "unbuild", item, cells} take those blocks down and pick them up; refuses without
//                    the tool that harvests them (reason: need_tool); then {type: "build_done", undo: true, reason, removed, left}
//   When a creeper blows up near him and he's free, he fills the crater with dirt, then
//   {type: "crater", reason, placed, left, username} (reason: done | no_dirt | out_of_dirt | nothing_to_fill |
//   stuck | stopped | hurt | died | error; username: who he was with, if anyone)
//   While following (or showing), Steve fights hostile mobs near the player.
//   Commands with an id get exactly one reply: {type: "result", id, ok, message}.
//   Movement outcomes arrive later as {type: "goal_reached"} or {type: "path_failed", reason}.

const steve = require('./steve')
const { getUp, goToBed } = require('./bed')
const { comeTo, defend, follow, guard, nearbyMobs, show, stay } = require('./buddy')
const { useDoorOnRequest } = require('./doors')
const { planBuild, startBuild, startUnbuild } = require('./errands/build')
const { craft } = require('./errands/craft')
const { make } = require('./errands/make')
const { deposit, withdraw } = require('./errands/deposit')
const { callOffErrand, startErrand, stopErrand } = require('./errands/index')
const { startMine } = require('./errands/mine')
const { startGesture } = require('./gestures')
const { emit } = require('./link')
const { withPlayer } = require('./players')
const { worldNow } = require('./relay')
const { lookTarget, scout } = require('./scout')

// Commands that get a reply. A move command calls off the errand he's on.
const COMMANDS = {
  gather: startErrand,
  mine: startMine,
  stop_work: stopErrand,
  deposit,
  withdraw,
  craft,
  make,
  plan_build: planBuild,
  build: startBuild,
  unbuild: startUnbuild,
  look_target: lookTarget,
  scout,
  door: useDoorOnRequest,
  gesture: startGesture,
  world: worldNow,
  sleep: goToBed,
  wake: getUp,
  guard,
  defend,
  stay,
  show,
  come_to: comeTo,
  follow,
  nearby: (msg) => withPlayer(msg, nearbyMobs),
}

const MOVES = new Set(['stay', 'come_to', 'follow', 'show'])

function act (msg) {
  if (MOVES.has(msg.cmd)) callOffErrand()
  const command = COMMANDS[msg.cmd]
  if (!command) return { ok: false, message: `unknown action ${msg.cmd}` }
  return command(msg)
}

// Leaving and rejoining work while he's out of the world.
const PRESENCE = {
  leave: () => (steve.leave() ? { ok: true, message: 'left the game' } : { ok: true, message: 'not in the game' }),
  join: () => (steve.join() ? { ok: true, message: 'joining the game' } : { ok: true, message: 'already in the game' }),
}

async function handle (msg) {
  if (msg.id !== undefined) {
    let result
    try {
      if (PRESENCE[msg.cmd]) result = PRESENCE[msg.cmd]()
      else result = steve.bot && steve.bot.entity ? await act(msg) : { ok: false, message: 'not in the world right now' }
    } catch (e) {
      result = { ok: false, message: e.message }
    }
    emit({ type: 'result', id: msg.id, ...result })
    return
  }
  if (!steve.bot || !steve.bot.entity) return
  switch (msg.cmd) {
    case 'chat':
      steve.bot.chat(String(msg.text).slice(0, 256))
      break
    case 'whisper':
      steve.bot.whisper(String(msg.username), String(msg.text).slice(0, 200))
      break
    default:
      console.log('[body] unknown command', msg)
  }
}

module.exports = { act, handle }
