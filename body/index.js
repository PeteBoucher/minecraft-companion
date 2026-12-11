// The companion's body: a mineflayer bot that relays game events to the Python
// brain and performs the actions it sends back. No decisions are made here.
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
//                  {id, cmd: "guard", spare: [mob names]} mobs Steve leaves alone (the player's defeat challenge)
//                  {id, cmd: "world"} -> time (ticks into the day, 0-23999), raining, thunder, dimension
//                  {id, cmd: "door", action: "open" | "close"} the nearest door, trapdoor or gate (walks over if needed)
//                  {id, cmd: "gesture", kind: "nod" | "wave" | "point" | "celebrate", direction?, username?}
//                  {id, cmd: "gather", item, items?: [names], blocks: [names], count, how: "surface" | "face" | "tree",
//                    protect: [{x, y, z, r}]} start an errand: dig the nearest blocks he can reach without leaving
//                    a pit (see diggable), or fell whole trees, until he has `count` more of `items` (default [item]). Answers at once; then
//                    {type: "errand_progress", item, got, want} and finally {type: "errand_done", reason, item, got, want}
//                    (+ trees, planted, unplanted for trees)
//                    (reason: done | none_left | need_tool (+block) | hurt | full | died | stopped | error)
//                  {id, cmd: "stop_work"} end the errand (so does any move command)
//                  {id, cmd: "deposit", x, y, z, items: [names]} walk to that chest and put those items in
//                  {id, cmd: "look_target", username} -> the chest or barrel the player is looking at, as `block`
//                  {id, cmd: "craft", items: [names], x?, y?, z?} walk to a crafting table (that one, or the
//                    nearest) and make the first of these he can, crafting the parts too (logs -> planks -> sticks)
//                    -> {ok, item} or {ok: false, reason: no_table | far | missing, table?}
//   While following (or showing), Steve fights hostile mobs near the player.
//   Commands with an id get exactly one reply: {type: "result", id, ok, message}.
//   Movement outcomes arrive later as {type: "goal_reached"} or {type: "path_failed", reason}.

const fs = require('fs')
const net = require('net')
const path = require('path')
const mineflayer = require('mineflayer')
const { pathfinder, Movements, goals } = require('mineflayer-pathfinder')
const { Vec3 } = require('vec3')

const cfg = {
  host: process.env.MC_HOST || 'localhost',
  port: Number(process.env.MC_PORT || 25565),
  version: process.env.MC_VERSION || '26.1',
  username: process.env.BOT_NAME || 'Steve',
  linkHost: process.env.BODY_HOST || '127.0.0.1',
  linkPort: Number(process.env.BODY_PORT || 7790),
}

// Everything the body prints also goes to logs/body.log (next to the brain's log), with a time.
const LOG_FILE = path.join(__dirname, '..', 'logs', 'body.log')
fs.mkdirSync(path.dirname(LOG_FILE), { recursive: true })
const print = console.log
console.log = (...args) => {
  print(...args)
  const line = args.map((a) => (typeof a === 'string' ? a : JSON.stringify(a))).join(' ')
  const now = new Date()
  const stamp = `${now.toLocaleString('sv-SE')},${String(now.getMilliseconds()).padStart(3, '0')}` // like the brain log
  fs.appendFile(LOG_FILE, `${stamp} ${line}\n`, () => {})
}

const brains = new Set()
let bot = null

function emit (event) {
  const line = JSON.stringify(event) + '\n'
  for (const sock of brains) sock.write(line)
}

function startBot () {
  bot = mineflayer.createBot({
    host: cfg.host,
    port: cfg.port,
    version: cfg.version,
    username: cfg.username,
    auth: 'offline',
  })

  bot.loadPlugin(pathfinder)

  let movementsReady = false
  bot.on('spawn', () => {
    if (movementsReady) {
      // Back from dying: the old fight is over and the follow goal points at stale entities.
      fighting = null
      retreating = false
      if (errand) finishErrand('died')
      resume()
      emit({ type: 'spawn', username: bot.username, respawn: true })
      return
    }
    movementsReady = true
    // Steve is a guest in our world: he never breaks or places blocks while walking. On an errand
    // he only breaks the blocks he's gathering (see mayBreak); digging his way to them left
    // gouges and drops all over a hillside.
    bot.pathfinder.setMovements(makeMoves())
    bot.on('physicsTick', openDoorsOnTheWay)
    noteGatesWeOpen()
    bot.on('physicsTick', watchForStuck)
    bot.on('physicsTick', companionTick)
    bot.on('physicsTick', swim)
    bot.on('health', watchHealth)
    bot.on('blockUpdate', watchDigs)
    bot.on('path_reset', () => { livePath = [] })
    bot.on('path_stop', () => { livePath = [] })
    bot.on('goal_reached', () => emit({ type: 'goal_reached' }))
    bot.on('path_update', (r) => {
      livePath = r.path
      if ((r.status === 'noPath' || r.status === 'timeout') && fighting) {
        unreachable.set(fighting.id, Date.now()) // a skeleton up on a cliff: leave it, don't teleport away
        fighting = null
        resume()
        return
      }
      if ((r.status === 'noPath' || r.status === 'timeout') && showing) {
        showing = null
        resume()
        return
      }
      if ((r.status === 'noPath' || r.status === 'timeout') && !errand) {
        bot.pathfinder.setGoal(null)
        emit({ type: 'path_failed', reason: r.status })
      }
    })
    console.log(`[body] spawned as ${bot.username}`)
    emit({ type: 'spawn', username: bot.username })
  })
  bot.on('chat', (username, message) => {
    if (username === bot.username) return
    faceSpeaker(username)
    emit({ type: 'chat', username, message })
  })
  bot.on('whisper', (username, message) => {
    if (username !== bot.username) emit({ type: 'whisper', username, message })
  })
  bot.on('message', (msg) => relaySystemMessage(msg))
  bot.on('rain', relayWeather)
  bot.on('weatherUpdate', relayWeather)
  bot.on('time', watchForDusk)
  bot.on('playerJoined', (p) => {
    if (p.username !== bot.username) emit({ type: 'player_joined', username: p.username })
  })
  bot.on('playerLeft', (p) => emit({ type: 'player_left', username: p.username }))
  bot.on('kicked', (reason) => console.log('[body] kicked:', JSON.stringify(reason)))
  bot.on('error', (err) => console.log('[body] error:', err.message))
  bot.on('end', (reason) => {
    console.log(`[body] disconnected (${reason}); reconnecting in 10s`)
    emit({ type: 'disconnected', reason: String(reason) })
    bot = null
    lastWeather = null
    wasDay = null
    setTimeout(startBot, 10_000)
  })
}

// Deaths and advancements arrive as translated system messages: the key says what happened,
// the first argument is the player.
function relaySystemMessage (msg) {
  const key = msg.translate || ''
  const args = (msg.with || []).map((part) => part.toString())
  const username = args[0]
  if (!username || username === bot.username) return
  if (key.startsWith('death.')) {
    emit({ type: 'death', username, text: msg.toString() })
  } else if (key.startsWith('chat.type.advancement.')) {
    const title = (args[1] || '').replace(/^\[|\]$/g, '')
    emit({ type: 'advancement', username, title, kind: key.split('.').pop() })
  }
}

let lastWeather = null
// Like Minecraft itself: a thunderstorm needs rain AND a thunder level near full. The thunder level
// alone drifts up and down on clear days too (that was the cause of false storm warnings).
function isThundering () {
  return bot.isRaining && bot.thunderState > 0.9
}

function relayWeather () {
  const now = { raining: bot.isRaining, thunder: isThundering() }
  if (lastWeather && now.raining === lastWeather.raining && now.thunder === lastWeather.thunder) return
  const first = lastWeather === null
  lastWeather = now
  if (!first) emit({ type: 'weather', ...now }) // the first reading is just how things were when Steve joined
}

// Sunset starts at 12000 ticks; monsters spawn from about 13000. One event per evening,
// and none when Steve joins at night.
const DUSK = 12000
const DAWN = 23000
let wasDay = null
function watchForDusk () {
  const t = bot.time.timeOfDay
  const day = t < DUSK || t >= DAWN
  if (wasDay === true && !day) emit({ type: 'dusk', dimension: bot.game.dimension })
  wasDay = day
}

function makeMoves () {
  const moves = new Movements(bot)
  moves.canDig = false
  moves.scafoldingBlocks = [] // never places blocks to get somewhere
  moves.allow1by1towers = false
  moves.maxDropDown = 6 // enough to hop out of a tree; costs a little fall damage
  // mineflayer-pathfinder 2.4.5 can't path through doors: canOpenDoors only covers fence gates, and
  // a door's upper half counts as a wall to dig through. So plan as if wooden doors were open
  // (they count as walk-through, like carpets) and let openDoorsOnTheWay() open them for real.
  moves.canOpenDoors = true // still useful for fence gates
  for (const id of woodenDoorIds()) moves.carpets.add(id)
  return moves
}

function woodenDoorIds () {
  return bot.registry.blocksArray.filter((b) => b.name.endsWith('_door') && b.name !== 'iron_door').map((b) => b.id)
}

// The pathfinder's own path array. It drops nodes as Steve reaches them, so it always holds
// what's still ahead of him. Cleared when the pathfinder starts over or stops.
let livePath = []
const openedByUs = new Map() // "x,y,z" -> pos, for doors Steve opened and should close again
const lastDoorUse = new Map() // "x,y,z" -> time, so no door is flipped more than once a second

function isOpen (block) {
  return String(block.getProperties().open) === 'true'
}

// Is this door cell among the next few steps of Steve's path?
function doorAhead (pos, steps) {
  return livePath.slice(0, steps).some((n) => Math.floor(n.x) === pos.x && Math.floor(n.z) === pos.z && Math.abs(Math.floor(n.y) - pos.y) <= 1)
}

// Is Steve's body (0.6 wide) completely out of the door's block?
function clearOf (pos) {
  const p = bot.entity.position
  const margin = 0.35
  return p.x + margin < pos.x || p.x - margin > pos.x + 1 || p.z + margin < pos.z || p.z - margin > pos.z + 1
}

// A door flipped this often is a loop (following someone through it while his path keeps being
// recalculated): he leaves it open and doesn't touch it for a while.
const FLIP_LIMIT = 4
const FLIP_WINDOW_MS = 15000
const LEAVE_ALONE_MS = 60000
const doorFlips = new Map() // "x,y,z" -> recent times he opened or closed it
const leftAlone = new Map() // "x,y,z" -> until when

function useDoor (door, key, now) {
  lastDoorUse.set(key, now)
  const flips = (doorFlips.get(key) || []).filter((t) => now - t < FLIP_WINDOW_MS)
  flips.push(now)
  doorFlips.set(key, flips)
  if (flips.length > FLIP_LIMIT) {
    leftAlone.set(key, now + LEAVE_ALONE_MS)
    openedByUs.delete(key)
    doorFlips.delete(key)
    console.log(`[body] kept opening and closing the ${door.name} at ${key}; leaving it open for a minute`)
    if (isOpen(door)) return
  }
  bot.activateBlock(door).catch(() => {})
}

function leftAloneNow (key, now) {
  if ((leftAlone.get(key) ?? 0) > now) return true
  leftAlone.delete(key)
  return false
}

// The pathfinder opens fence gates by itself (canOpenDoors) but never shuts them, so animals got
// out of pens Steve followed someone into. Note each closed gate it opens; openDoorsOnTheWay
// closes it again once he's through, like his doors. Gates someone else left open stay open.
let doorRequest = false // a player asked for this door: it isn't Steve's to close again
function noteGatesWeOpen () {
  if (bot._gateWatch) return // once per bot, not on every respawn
  bot._gateWatch = true
  const activate = bot.activateBlock.bind(bot)
  bot.activateBlock = (block, ...rest) => {
    if (!doorRequest && block && block.name.endsWith('_fence_gate') && !isOpen(block)) {
      const key = block.position.toString()
      openedByUs.set(key, block.position)
      lastDoorUse.set(key, Date.now())
      console.log(`opened ${block.name} at ${key} on the way; will close it behind him`)
    }
    return activate(block, ...rest)
  }
}

// Open closed wooden doors that are on the path just ahead; close the ones we opened once
// they're no longer ahead and Steve is out of the doorway. Doors not on the path are never
// touched (opening every nearby door made Steve reopen one he'd just closed, forever).
function openDoorsOnTheWay () {
  const now = Date.now()
  const ready = (key) => now - (lastDoorUse.get(key) ?? 0) > 1000
  for (const [key, pos] of openedByUs) {
    const door = bot.blockAt(pos)
    if (!door || !(door.name.endsWith('_door') || door.name.endsWith('_fence_gate'))) { openedByUs.delete(key); continue }
    if (leftAloneNow(key, now)) { openedByUs.delete(key); continue }
    // Well past it, not just out of the doorway: his path is often empty for a moment while it's
    // being recalculated, and closing then made him flip the door forever.
    const past = bot.entity.position.distanceTo(pos.offset(0.5, 0, 0.5)) >= 2
    if (doorAhead(pos, 6) || !clearOf(pos) || !past || !ready(key)) continue
    if (isOpen(door)) {
      useDoor(door, key, now)
      if (door.name.endsWith('_fence_gate')) console.log(`closed ${door.name} at ${key} behind him`)
    }
    openedByUs.delete(key)
    return
  }
  if (!bot.pathfinder.isMoving()) return
  for (const pos of bot.findBlocks({ matching: woodenDoorIds(), maxDistance: 3, count: 6 })) {
    const key = pos.toString()
    const door = bot.blockAt(pos)
    if (!door || door.getProperties().half !== 'lower' || isOpen(door) || !ready(key) || leftAloneNow(key, now)) continue
    if (!doorAhead(pos, 4)) continue
    openedByUs.set(key, pos)
    useDoor(door, key, now)
    return
  }
}

// Asked to open or close a door: the nearest wooden door, trapdoor or fence gate within
// DOOR_RANGE that isn't already that way. Walks within reach first if he has to.
const DOOR_RANGE = 8
const REACH = 4
function isOpenable (b) {
  return (b.name.endsWith('_door') || b.name.endsWith('_trapdoor') || b.name.endsWith('_fence_gate'))
}
async function useDoorOnRequest (msg) {
  const open = msg.action === 'open'
  const want = open ? 'open' : 'close'
  const found = bot.findBlocks({ matching: (b) => isOpenable(b), maxDistance: DOOR_RANGE, count: 20 })
    .map((pos) => bot.blockAt(pos))
    .filter((b) => b && !(b.name.endsWith('_door') && b.getProperties().half === 'upper'))
  if (!found.length) return { ok: false, message: `no door, trapdoor or gate within ${DOOR_RANGE} blocks of Steve` }
  const wooden = found.filter((b) => !b.name.startsWith('iron_'))
  const todo = wooden.filter((b) => isOpen(b) !== open)
  if (!todo.length) {
    if (wooden.length) return { ok: true, message: `the ${wooden[0].name.replace(/_/g, ' ')} next to Steve is already ${open ? 'open' : 'closed'}` }
    return { ok: false, message: 'only iron doors here; those need a button or lever' }
  }
  const eyes = bot.entity.position.offset(0, 1.6, 0)
  todo.sort((a, b) => a.position.distanceTo(eyes) - b.position.distanceTo(eyes))
  const door = todo[0]
  const key = door.position.toString()
  const name = door.name.replace(/_/g, ' ')
  if (door.position.offset(0.5, 0.5, 0.5).distanceTo(eyes) > REACH) {
    showing = fighting = null
    try {
      await withTimeout(bot.pathfinder.goto(new goals.GoalNear(door.position.x, door.position.y, door.position.z, 2)), 10000)
    } catch (e) {
      resume()
      return { ok: false, message: `couldn't get to the ${name}` }
    }
  }
  try {
    if (!open && !clearOf(door.position)) return { ok: false, message: `Steve is standing in the ${name}'s way` }
    openedByUs.delete(key) // it's the player's door now: don't flip it back later
    lastDoorUse.set(key, Date.now())
    doorRequest = true
    try {
      await bot.activateBlock(bot.blockAt(door.position))
    } finally {
      doorRequest = false
    }
    return { ok: true, message: `${open ? 'opened' : 'closed'} the ${name}` }
  } finally {
    resume() // back to following whoever he was with (or standing still)
  }
}

function withTimeout (promise, ms) {
  let timer
  return Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), ms) })])
    .finally(() => clearTimeout(timer))
}

// If Steve is meant to be walking but hasn't got anywhere for a while (stuck on a door, a
// fence corner, ...), give up and tell the brain, which teleports him to the player instead.
const STUCK_MS = 8000
let stuckCheck = null // { pos, since }
function watchForStuck () {
  if (!bot.pathfinder.isMoving()) { stuckCheck = null; return }
  const now = Date.now()
  if (!stuckCheck || bot.entity.position.distanceTo(stuckCheck.pos) > 1.5) {
    stuckCheck = { pos: bot.entity.position.clone(), since: now }
  } else if (now - stuckCheck.since > STUCK_MS) {
    stuckCheck = null
    console.log('[body] stuck, giving up on this path')
    bot.pathfinder.setGoal(null)
    if (errand) return // the errand skips that block and tries another
    if (fighting || showing) { fighting = showing = null; resume(); return }
    emit({ type: 'path_failed', reason: 'stuck' })
  }
}

// Turn to look at whoever just talked to Steve, like a person would. Not mid-fight (he'd stop
// aiming at the mob), and only when they're close enough to see it. While walking, the pathfinder
// turns him back toward where he's going.
const FACE_RANGE = 32
function faceSpeaker (username) {
  if (fighting) return
  const speaker = playerEntity(username)
  if (!speaker.entity || speaker.entity.position.distanceTo(bot.entity.position) > FACE_RANGE) return
  bot.lookAt(speaker.entity.position.offset(0, 1.62, 0)).catch(() => {})
}

function playerEntity (username) {
  const name = String(username).toLowerCase()
  const player = Object.values(bot.players).find((p) => p.username.toLowerCase() === name)
  if (!player) return { error: `${username} is not online` }
  if (!player.entity) return { error: `${player.username} is too far away to see` }
  return { entity: player.entity, username: player.username }
}

const NOT_MOBS = new Set(['player', 'projectile', 'other', 'object', 'orb', 'living']) // living = armour stands
// minecraft-data types these as plain 'mob', but they attack players
const ALSO_HOSTILE = new Set(['ghast', 'magma_cube', 'phantom', 'shulker', 'slime', 'ender_dragon', 'hoglin'])

function nearbyMobs (target, radius = 24) {
  const counts = { hostile: {}, other: {} }
  for (const e of Object.values(bot.entities)) {
    if (e === bot.entity || NOT_MOBS.has(e.type) || !e.name) continue
    if (e.position.distanceTo(target.entity.position) > radius) continue
    const group = e.type === 'hostile' || ALSO_HOSTILE.has(e.name) ? counts.hostile : counts.other
    group[e.name] = (group[e.name] || 0) + 1
  }
  const list = (g) => Object.entries(g).map(([name, n]) => `${n} ${name.replace(/_/g, ' ')}`).join(', ')
  const hostile = list(counts.hostile)
  const other = list(counts.other)
  return {
    ok: true,
    message: `within ${radius} blocks of ${target.username}: ` +
      (hostile ? `hostile mobs: ${hostile}` : 'no hostile mobs') +
      (other ? `; other creatures: ${other}` : '')
  }
}

// ---- being a buddy: what Steve is doing for whom ----

let following = null // username Steve follows; resumed after a fight or a show-and-tell
let showing = null // { pos, username, until }: walked over to a find, waiting for the player
let fighting = null // the mob Steve is fighting
let lastTick = 0
let lastHit = 0
const spare = new Set() // the player's defeat-challenge mobs: theirs to defeat, not Steve's
const unreachable = new Map() // entity id -> time Steve gave up reaching it
// Hostile, but hitting them makes things worse (explosions, angry endermen and piglins) or they're bosses.
const NEVER_ATTACK = new Set(['creeper', 'enderman', 'zombified_piglin', 'piglin', 'warden', 'ender_dragon', 'wither', 'ghast', 'phantom', 'shulker'])

function resume () {
  if (showing) {
    bot.pathfinder.setGoal(new goals.GoalNear(showing.pos.x, showing.pos.y, showing.pos.z, 2))
    return
  }
  const buddy = following && playerEntity(following)
  if (buddy && buddy.entity) bot.pathfinder.setGoal(new goals.GoalFollow(buddy.entity, 2), true)
  else bot.pathfinder.setGoal(null)
}

function isHostile (e) {
  return (e.type === 'hostile' || ALSO_HOSTILE.has(e.name)) && !NEVER_ATTACK.has(e.name)
}

// Mobs that attack from a distance: Steve goes after them when they're further from the player.
const RANGED = new Set(['skeleton', 'stray', 'bogged', 'pillager', 'witch', 'blaze', 'drowned'])
const GUARD_MELEE = 10 // blocks from the player: zombies, spiders, ... this close get chased off
const GUARD_RANGED = 16 // skeletons shoot from further away
const GUARD_STEVE = 5 // anything this close to Steve himself
const CHASE_MAX = 24 // never run further than this from Steve's spot to start a fight
const BUDDY_LEASH = 24 // drop a fight when the player gets this far away, so Steve doesn't lose them

function guardedPlayer () {
  const name = showing ? showing.username : following
  const buddy = name && playerEntity(name)
  return buddy && buddy.entity ? buddy.entity : null
}

// On an errand: the nearest hostile mob close enough to Steve to be a danger to him.
function threatToSteve () {
  const me = bot.entity.position
  let best = null
  for (const e of Object.values(bot.entities)) {
    if (!e.name || !isHostile(e) || Date.now() - (unreachable.get(e.id) ?? 0) < 30000) continue
    const d = e.position.distanceTo(me)
    if (d < GUARD_STEVE && (!best || d < best.d)) best = { e, d }
  }
  return best && best.e
}

async function waitOutFight () {
  while (fighting && errand) await sleep(250)
}

// The hostile mob most threatening to the player Steve is with: the one closest to them.
function findThreat () {
  const buddy = guardedPlayer()
  if (!buddy) return null
  const me = bot.entity.position
  let best = null
  for (const e of Object.values(bot.entities)) {
    if (!e.name || !isHostile(e) || spare.has(e.name)) continue
    if (Date.now() - (unreachable.get(e.id) ?? 0) < 30000) continue
    const d = e.position.distanceTo(me)
    const toBuddy = e.position.distanceTo(buddy.position)
    const near = toBuddy < (RANGED.has(e.name) ? GUARD_RANGED : GUARD_MELEE) || d < GUARD_STEVE
    if (near && d < CHASE_MAX && (!best || toBuddy < best.toBuddy)) best = { e, toBuddy }
  }
  return best && best.e
}

// ---- gestures: body language while the brain thinks and talks ----

// Compass words (from the brain's notes) as (dx, dz); north is -Z, east is +X.
const DIRECTIONS = {
  north: [0, -1], 'north-east': [1, -1], east: [1, 0], 'south-east': [1, 1],
  south: [0, 1], 'south-west': [-1, 1], west: [-1, 0], 'north-west': [-1, -1]
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
let gesturing = false

async function crouch (times, ms) {
  for (let i = 0; i < times; i++) {
    bot.setControlState('sneak', true)
    await sleep(ms)
    bot.setControlState('sneak', false)
    await sleep(ms)
  }
}

// nod: two quick crouches, "got it". wave: two arm swings at the player. point: turn toward a compass direction, swing the arm, then
// look back at the player. celebrate: a few hops with crouches in between. Never mid-fight, and
// one at a time; when he's walking, the pathfinder decides where he looks.
async function gesture (msg) {
  if (fighting || gesturing) {
    console.log(`[body] skipped ${msg.kind} gesture (${fighting ? 'fighting' : 'busy'})`)
    return
  }
  gesturing = true
  try {
    if (msg.kind === 'nod') {
      await crouch(2, 150)
    } else if (msg.kind === 'wave') {
      if (msg.username) faceSpeaker(msg.username)
      for (let i = 0; i < 2; i++) {
        bot.swingArm('right')
        await sleep(350)
      }
    } else if (msg.kind === 'point' && DIRECTIONS[msg.direction]) {
      // Stop walking for a moment (the pathfinder would steer his head back to the path) and
      // snap round, like a player flicking the mouse, so the point is easy to see.
      const [dx, dz] = DIRECTIONS[msg.direction]
      bot.pathfinder.setGoal(null)
      console.log(`[body] pointing ${msg.direction}`)
      await bot.look(Math.atan2(-dx, -dz), 0.2, true)
      for (let i = 0; i < 2; i++) {
        bot.swingArm('right')
        await sleep(400)
      }
      await sleep(1200)
      if (msg.username) faceSpeaker(msg.username)
      await sleep(300)
      resume()
    } else if (msg.kind === 'celebrate' && !swimming) {
      for (let i = 0; i < 3; i++) {
        bot.setControlState('jump', true)
        await sleep(300)
        bot.setControlState('jump', false)
        await crouch(1, 120)
      }
    }
  } finally {
    bot.setControlState('sneak', false)
    gesturing = false
  }
}

// ---- archaeology ----

// Trail ruins and desert temples hide treasure in suspicious gravel and sand. Only a brush gets
// it out; breaking the block any other way destroys it. Steve tells the brain when a player
// breaks one, and when an uncovered one is near the player he's with, so he can suggest a brush.
const SUSPICIOUS = new Set(['suspicious_gravel', 'suspicious_sand'])
const DIG_REACH = 6
const SPOT_RADIUS = 12
const SPOT_AGAIN_MS = 10 * 60 * 1000
const SAME_SITE = 48
let spotted = [] // { pos, at }: dig sites already pointed out
let lastDigScan = 0

function nearestPlayerTo (pos, range) {
  let best = null
  for (const p of Object.values(bot.players)) {
    if (p.username === bot.username || !p.entity) continue
    const d = p.entity.position.distanceTo(pos)
    if (d <= range && (!best || d < best.d)) best = { username: p.username, d }
  }
  return best
}

function watchDigs (oldBlock, newBlock) {
  if (!oldBlock || !newBlock || !SUSPICIOUS.has(oldBlock.name)) return
  // Brushing turns it into plain gravel or sand; breaking it leaves air.
  if (newBlock.name !== 'air' && newBlock.name !== 'cave_air') return
  const player = nearestPlayerTo(oldBlock.position, DIG_REACH)
  if (player) emit({ type: 'dig_site', what: 'broke', username: player.username, block: oldBlock.name })
}

function scanForDigSite () {
  const name = showing ? showing.username : following
  const buddy = guardedPlayer()
  if (!buddy) return
  const now = Date.now()
  spotted = spotted.filter((s) => now - s.at < SPOT_AGAIN_MS)
  const ids = [...SUSPICIOUS].map((n) => bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
  const found = bot.findBlocks({ point: buddy.position, matching: ids, maxDistance: SPOT_RADIUS, count: 8 })
    .find((pos) => exposed(pos))
  if (!found || spotted.some((s) => s.pos.distanceTo(found) < SAME_SITE)) return
  spotted.push({ pos: found, at: now })
  const block = bot.blockAt(found).name
  console.log(`[body] ${block} near ${name}`)
  emit({ type: 'dig_site', what: 'spotted', username: name, block, distance: Math.round(found.distanceTo(buddy.position)) })
}

// ---- staying alive ----

// Mineflayer bots sink like stones. Holding jump in water (or lava) makes Steve float and paddle
// like a player. If he's still running out of air (under ice, a current he can't get out of),
// the brain teleports him back to his player.
let swimming = false
let lastGasp = 0
function swim () {
  const wet = bot.entity.isInWater || bot.entity.isInLava
  if (wet) bot.setControlState('jump', true) // every tick: the pathfinder resets controls
  else if (swimming) bot.setControlState('jump', false)
  swimming = wet
  if (wet && bot.oxygenLevel !== undefined && bot.oxygenLevel < 6 && Date.now() - lastGasp > 10000) {
    lastGasp = Date.now()
    console.log('[body] running out of air')
    bot.pathfinder.setGoal(null)
    emit({ type: 'path_failed', reason: 'drowning' })
  }
}

// At 4 hearts Steve stops fighting and stays by his player until he's healed (the brain keeps
// him fed, so he heals like a player does).
const RETREAT_HP = 8
const BRAVE_HP = 14
let retreating = false
function watchHealth () {
  if (bot.health <= 0) return
  if (!retreating && bot.health <= RETREAT_HP) {
    retreating = true
    console.log(`[body] hurt (${bot.health}), backing off`)
    if (fighting) { fighting = null; resume() }
    emit({ type: 'hurt', health: Math.round(bot.health) })
  } else if (retreating && bot.health >= BRAVE_HP) {
    retreating = false
    console.log('[body] healed, ready to fight again')
  }
}

// Best first. Steve keeps his best weapon in hand, so he's ready when a fight starts: the sword
// he earned, or a better one a player gave him.
const WEAPONS = ['netherite_sword', 'diamond_sword', 'iron_sword', 'copper_sword', 'stone_sword', 'golden_sword',
  'wooden_sword', 'netherite_axe', 'diamond_axe', 'iron_axe', 'copper_axe', 'stone_axe', 'golden_axe', 'wooden_axe',
  'mace', 'trident']
const rank = (item) => (item ? WEAPONS.indexOf(item.name) : -1)
let equipping = false
let lastWeaponCheck = 0
function holdBestWeapon () {
  if (equipping || (errand && !fighting)) return // on an errand he holds the right tool, unless he's fighting
  let best = null
  for (const item of bot.inventory.items()) {
    if (rank(item) !== -1 && (!best || rank(item) < rank(best))) best = item
  }
  const held = bot.heldItem
  if (!best || (rank(held) !== -1 && rank(held) <= rank(best))) return
  equipping = true
  bot.equip(best, 'hand')
    .then(() => console.log(`[body] holding ${best.name}`))
    .catch((err) => console.log('[body] equip failed:', err.message))
    .finally(() => { equipping = false })
}

function companionTick () {
  const now = Date.now()
  if (now - lastTick < 250) return
  lastTick = now
  if (now - lastWeaponCheck > 2000) { lastWeaponCheck = now; holdBestWeapon() }
  if (now - lastDigScan > 5000) { lastDigScan = now; scanForDigSite() }
  if (fighting) {
    const buddy = guardedPlayer()
    const gone = !bot.entities[fighting.id] || fighting.position.distanceTo(bot.entity.position) > CHASE_MAX ||
      (buddy && buddy.position.distanceTo(bot.entity.position) > BUDDY_LEASH)
    if (gone) { fighting = null; resume(); return }
    const d = fighting.position.distanceTo(bot.entity.position)
    if (d < 3.2) {
      bot.lookAt(fighting.position.offset(0, fighting.height * 0.8, 0), true).catch(() => {})
      if (now - lastHit > 650) { lastHit = now; bot.attack(fighting) } // sword cooldown
    }
    return
  }
  if (errand && !retreating) {
    // Out on his own: nobody to guard, but he stands up for himself. The errand waits.
    const threat = threatToSteve()
    if (threat) {
      fighting = threat
      holdBestWeapon()
      console.log(`[body] defending himself from ${threat.name}`)
      bot.pathfinder.setGoal(new goals.GoalFollow(threat, 1), true)
      return
    }
  }
  if ((following || showing) && !retreating) {
    const threat = findThreat()
    if (threat) {
      fighting = threat
      holdBestWeapon()
      console.log(`[body] fighting ${threat.name}`)
      bot.pathfinder.setGoal(new goals.GoalFollow(threat, 1), true)
      return
    }
  }
  if (showing) {
    const buddy = playerEntity(showing.username)
    const arrived = buddy.entity && buddy.entity.position.distanceTo(showing.pos) < 4
    if (arrived || now > showing.until) { showing = null; resume(); return }
    if (!bot.pathfinder.isMoving()) bot.lookAt(showing.pos.offset(0.5, 0.5, 0.5)).catch(() => {})
  }
}

const AIRY = new Set(['air', 'cave_air', 'water'])
// A block players could actually see: open to air or water on some side (no x-ray ore hints).
function exposed (pos) {
  return [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]].some(([dx, dy, dz]) => {
    const b = bot.blockAt(pos.offset(dx, dy, dz))
    return b && AIRY.has(b.name)
  })
}

// Logs only count as a tree with natural leaves above (log walls of houses don't). Leaves
// that players place are "persistent"; leaves that grew with the tree aren't. A tall trunk
// (giant jungle and spruce) is followed up to where its leaves start.
const TRUNK_MAX = 40
function inTree (pos) {
  const wood = bot.blockAt(pos)?.name
  let top = pos
  for (let i = 0; i < TRUNK_MAX && bot.blockAt(top.offset(0, 1, 0))?.name === wood; i++) top = top.offset(0, 1, 0)
  const naturalLeavesAround = (at, from, to) => {
    for (let dy = from; dy <= to; dy++) {
      for (let dx = -2; dx <= 2; dx++) {
        for (let dz = -2; dz <= 2; dz++) {
          const b = bot.blockAt(at.offset(dx, dy, dz))
          if (b && b.name.endsWith('_leaves') && String(b.getProperties().persistent) === 'false') return true
        }
      }
    }
    return false
  }
  return naturalLeavesAround(pos, 0, 7) || (top.y - pos.y > 4 && naturalLeavesAround(top, -3, 3))
}

function scout (msg) {
  const radius = Math.min(Number(msg.radius) || 24, 32)
  const me = bot.entity.position
  let best = null
  const consider = (kind, name, pos) => {
    const d = pos.distanceTo(me)
    if (!best || d < best.d) best = { kind, name, pos, d }
  }
  const ids = (msg.blocks || []).map((n) => bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
  if (ids.length) {
    for (const pos of bot.findBlocks({ matching: ids, maxDistance: radius, count: 64 })) {
      const name = bot.blockAt(pos).name
      if (exposed(pos) && (!name.endsWith('_log') || inTree(pos))) consider('block', name, pos)
    }
  }
  const mobs = new Set(msg.mobs || [])
  for (const e of Object.values(bot.entities)) {
    if (e.name && mobs.has(e.name) && e.position.distanceTo(me) <= radius) consider('mob', e.name, e.position.floored())
  }
  if (!best) return { ok: false, message: 'nothing like that nearby' }
  const { kind, name, pos, d } = best
  return { ok: true, message: `${name} ${Math.round(d)} blocks away`, found: { kind, name, x: pos.x, y: pos.y, z: pos.z, distance: Math.round(d) } }
}

// ---- errands: gathering on his own ----

// Natural ground and plants: the only blocks an errand may break, besides its own targets (which
// must also pass mayBreak). Never ores unless asked for, logs (they could be a house wall) or anything crafted.
const NATURAL = new Set(['stone', 'deepslate', 'granite', 'diorite', 'andesite', 'tuff', 'calcite', 'dirt',
  'grass_block', 'coarse_dirt', 'podzol', 'rooted_dirt', 'mud', 'clay', 'sand', 'red_sand', 'gravel', 'sandstone',
  'red_sandstone', 'snow', 'snow_block', 'short_grass', 'tall_grass', 'fern', 'large_fern', 'dead_bush',
  'moss_block', 'moss_carpet', 'netherrack'])
const isNatural = (name) => NATURAL.has(name) || name.endsWith('_leaves')
// Blocks that mean "players built this": nothing within PROTECT_GAP of one is ever broken.
// Villages are made of these too, so they're safe as well.
const BUILT = /_planks|_door|_trapdoor|_fence|_slab|_stairs|_wall|glass|_bed$|chest|barrel|furnace|smoker|crafting_table|torch|lantern|_carpet|_wool$|bricks|_sign|ladder|rail$|_concrete|glazed_terracotta|bookshelf|anvil|campfire|hopper|composter|lectern|cobblestone|smooth_|polished_|chiseled_|cut_|stripped_|farmland|dirt_path|hay_block|bell|scaffolding|flower_pot|_table$|loom|grindstone|stonecutter|cauldron|brewing_stand|beacon|jukebox|note_block|_button|lever|pressure_plate|redstone_(wire|torch|lamp|block)|repeater|comparator|piston|dispenser|dropper|observer|_banner|iron_bars|chain$|candle|shelf|copper_bulb|crafter|spawner/
const PROTECT_GAP = 2
const PROTECT_SCAN = 48 // blocks around Steve checked for builds
const PROTECT_EVERY_MS = 15000
const ERRAND_RADIUS = 48 // how far from where he is Steve looks for the next block
const CONTAINERS = new Set(['chest', 'trapped_chest', 'barrel'])

let errand = null // { item, targets: Set of block names, want, start, stop }
let zones = [] // areas the brain protects (around the storage chest...): { x, y, z, r }
let nearBuilds = new Set() // "x,y,z" within PROTECT_GAP of a built block
let protectedAt = 0

function refreshProtection () {
  const ids = bot.registry.blocksArray.filter((b) => BUILT.test(b.name)).map((b) => b.id)
  const set = new Set()
  for (const p of bot.findBlocks({ matching: ids, maxDistance: PROTECT_SCAN, count: 4000 })) {
    for (let dx = -PROTECT_GAP; dx <= PROTECT_GAP; dx++) {
      for (let dy = -PROTECT_GAP; dy <= PROTECT_GAP; dy++) {
        for (let dz = -PROTECT_GAP; dz <= PROTECT_GAP; dz++) set.add(`${p.x + dx},${p.y + dy},${p.z + dz}`)
      }
    }
  }
  nearBuilds = set
  protectedAt = Date.now()
}

function inZone (p) {
  return zones.some((z) => (p.x - z.x) ** 2 + (p.y - z.y) ** 2 + (p.z - z.z) ** 2 <= z.r * z.r)
}

// May Steve break this block? Used for the errand's own targets and by the pathfinder for
// anything in his way.
function mayBreak (block) {
  if (!block || !block.position) return false
  const name = block.name
  if (!isNatural(name) && !(errand && errand.targets.has(name))) return false
  if (name.endsWith('_leaves') && String(block.getProperties().persistent) === 'true') return false // player-placed
  const p = block.position
  return !nearBuilds.has(`${p.x},${p.y},${p.z}`) && !inZone(p)
}

function have (item) {
  return bot.inventory.items().filter((i) => i.name === item).reduce((n, i) => n + i.count, 0)
}

// An empty slot, or a stack of this item that isn't full yet.
function roomFor (item) {
  const stackSize = bot.registry.itemsByName[item]?.stackSize ?? 64
  return bot.inventory.emptySlotCount() > 0 || bot.inventory.items().some((i) => i.name === item && i.count < stackSize)
}

// Steve never digs holes he can't walk out of, and never digs into the ground.
//   surface: only the top layer, one block deep: open sky (or plants) above, and never the block
//            under one he just dug.
//   face:    only the outside of a cliff or hill: the air in front of it is open to the sky
//            (not a crevice or cave), it's no lower than where he started, and it was open before
//            he got there (so he never tunnels in).
const SIDES = [[1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1]]
function diggable (pos, e) {
  if (e.how === 'face') {
    if (pos.y < e.startY) return false
    return SIDES.some(([dx, dy, dz]) => {
      const front = pos.offset(dx, dy, dz)
      return !e.dug.has(front.toString()) && openToSky(front)
    })
  }
  const above = bot.blockAt(pos.offset(0, 1, 0))
  return Boolean(above) && above.boundingBox === 'empty' && !e.dug.has(above.position.toString())
}

// Air (or plants) all the way up: outside, not under an overhang or in a cave.
function openToSky (pos) {
  for (let y = pos.y; y < pos.y + 64; y++) {
    const b = bot.blockAt(new Vec3(pos.x, y, pos.z))
    if (!b) return true // above the loaded world
    if (b.boundingBox !== 'empty' && !b.name.endsWith('_leaves')) return false
  }
  return true
}

// Next to water, or under it: digging there is five times slower (more while swimming).
function wet (pos) {
  return [[0, 1, 0], [1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1]].some(([dx, dy, dz]) => {
    const b = bot.blockAt(pos.offset(dx, dy, dz))
    return b && (b.name === 'water' || String(b.getProperties().waterlogged) === 'true')
  })
}

// The nearest block he may dig, on dry land if there's any; underwater only when there isn't.
function nextTarget (e, skip) {
  // Checked during the search, not after it: the nearest few hundred dirt blocks are mostly
  // buried, and filtering those afterwards left nothing ("none left" in a field of grass).
  const ids = [...e.targets].map((n) => bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
  const ok = bot.findBlocks({
    matching: ids, // block types first (quick: whole sections without any are skipped)...
    useExtraInfo: (block) => !skip.has(block.position.toString()) && diggable(block.position, e) && mayBreak(block),
    maxDistance: ERRAND_RADIUS,
    count: 32
  })
  return ok.find((pos) => !wet(pos)) || ok[0]
}

// ---- trees: every log, top down, then a sapling ----
// Our rule: never leave a floating tree top. So Steve only takes on a tree he can finish from the
// ground (he never climbs or builds pillars), chops it from the top down (if he has to stop, what's
// left is a shorter tree, never a floating top) and then plants a sapling where it stood.

const REACH_LOG = 4.3 // a player reaches 4.5 blocks from the eyes; a little margin
const TREE_MAX_LOGS = 80
const TREE_SPREAD = 8 // blocks from the first log: big oak branches, acacia arms
const SOIL = new Set(['dirt', 'grass_block', 'podzol', 'coarse_dirt', 'rooted_dirt', 'mud', 'moss_block'])
const NEEDS_FOUR = new Set(['dark_oak', 'pale_oak']) // these saplings only grow as a 2x2
const NEAR = [-1, 0, 1].flatMap((dx) => [-1, 0, 1].flatMap((dy) => [-1, 0, 1].map((dz) => [dx, dy, dz])))
  .filter(([dx, dy, dz]) => dx || dy || dz)

// All the logs of the tree this log belongs to (same wood, touching, branches too), or a reason not to.
// A tree turned down still lists the logs found, so the whole of it can be skipped at once.
const TREE_SKIP_MAX = 400 // logs followed to skip a giant in one go
function treeOf (start, e) {
  const first = bot.blockAt(start)
  if (!first) return { why: 'not a tree', logs: [] }
  const wood = first.name
  const logs = []
  const seen = new Set([start.toString()])
  const queue = [start]
  while (queue.length && logs.length < TREE_SKIP_MAX) {
    const pos = queue.shift()
    logs.push(pos)
    for (const [dx, dy, dz] of NEAR) {
      const next = pos.offset(dx, dy, dz)
      const key = next.toString()
      if (seen.has(key) || Math.abs(next.x - start.x) > TREE_SPREAD || Math.abs(next.z - start.z) > TREE_SPREAD) continue
      seen.add(key)
      const b = bot.blockAt(next)
      if (b && b.name === wood) queue.push(next)
    }
  }
  const no = (why) => ({ why, logs })
  if (!inTree(start)) return no('not a tree')
  if (logs.length > TREE_MAX_LOGS) return no('too big')
  if (!logs.every((p) => mayBreak(bot.blockAt(p)))) return no('too close to something built')
  const inLogs = new Set(logs.map((p) => p.toString()))
  logs.sort((a, b) => b.y - a.y) // top first
  const stands = new Map()
  for (const log of logs) {
    const spot = standFor(log, inLogs)
    if (!spot) return no('too tall to reach from the ground')
    stands.set(log.toString(), spot)
  }
  const lowest = logs[logs.length - 1].y
  const base = logs.filter((p) => p.y === lowest && SOIL.has(bot.blockAt(p.offset(0, -1, 0))?.name))
  return { wood, logs, stands, base }
}

// A spot on the ground (not on the tree itself or its leaves) where Steve can stand and reach this log.
function standFor (log, inLogs) {
  const target = log.offset(0.5, 0.5, 0.5)
  let best = null
  for (let dx = -4; dx <= 4; dx++) {
    for (let dz = -4; dz <= 4; dz++) {
      for (let dy = -6; dy <= 1; dy++) {
        const feet = log.offset(dx, dy, dz)
        const d = feet.offset(0.5, 1.62, 0.5).distanceTo(target)
        if (d > REACH_LOG || (best && d >= best.d)) continue
        const below = bot.blockAt(feet.offset(0, -1, 0))
        const body = bot.blockAt(feet)
        const head = bot.blockAt(feet.offset(0, 1, 0))
        if (!below || !body || !head || below.boundingBox !== 'block' || body.boundingBox !== 'empty' || head.boundingBox !== 'empty') continue
        if (below.name.endsWith('_leaves') || inLogs.has(below.position.toString())) continue
        best = { feet, d }
      }
    }
  }
  return best && best.feet
}

// The nearest tree Steve can fell completely. Trees he can't are remembered and skipped whole
// (every log of them), and the search goes on past them: one giant mustn't hide the forest.
const TREE_SEARCH_ROUNDS = 20
function nextTree (e, skip) {
  const ids = [...e.targets].map((n) => bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
  for (let round = 0; round < TREE_SEARCH_ROUNDS; round++) {
    const candidates = bot.findBlocks({
      matching: ids,
      useExtraInfo: (block) => !skip.has(block.position.toString()) && mayBreak(block),
      maxDistance: ERRAND_RADIUS,
      count: 12
    })
    if (!candidates.length) return null
    for (const pos of candidates) {
      if (skip.has(pos.toString())) continue // part of a tree already turned down this round
      const tree = treeOf(pos, e)
      if (tree.stands) return tree
      console.log(`[body] leaving the tree at ${pos}: ${tree.why} (${tree.logs.length} logs)`)
      skip.add(pos.toString())
      for (const log of tree.logs) skip.add(log.toString())
    }
  }
  return null
}

async function fellTree (tree, e) {
  for (const log of tree.logs) {
    if (e.stop || errand !== e || bot.health <= RETREAT_HP || !roomFor(tree.wood)) return false
    const block = bot.blockAt(log)
    if (!block || block.name !== tree.wood) continue
    const spot = tree.stands.get(log.toString())
    for (let tries = 0; ; tries++) {
      await waitOutFight()
      if (e.stop || errand !== e || bot.health <= RETREAT_HP) return false
      try {
        await withTimeout(bot.pathfinder.goto(new goals.GoalBlock(spot.x, spot.y, spot.z)), 20000)
        await holdToolFor(bot.blockAt(log))
        await bot.dig(bot.blockAt(log), true)
        e.dug.add(log.toString())
        break
      } catch (err) {
        if (fighting && tries < 5) continue // a mob interrupted him: same log again after the fight
        // Stop here: going on lower down could leave the logs above floating.
        if (!e.stop) console.log(`[body] couldn't finish the ${tree.wood} at ${log}: ${err.message}`)
        return false
      }
    }
  }
  await collectAround(tree.base[0] || tree.logs[tree.logs.length - 1], 8)
  e.trees++
  await plantSapling(tree, e)
  return true
}

// Walk over every dropped item near `pos` to pick it up. A fight in between doesn't make him
// give up on them (it did: a zombie left a whole tree's logs lying on the ground).
const unreachableDrops = new Set() // item entity ids he couldn't get to; cleared for each errand
async function collectAround (pos, radius) {
  await sleep(500)
  const tried = unreachableDrops
  for (let i = 0; i < 16; i++) {
    await waitOutFight()
    const drop = Object.values(bot.entities).find((en) => en.name === 'item' && !tried.has(en.id) &&
      en.position.distanceTo(pos) < radius && en.position.distanceTo(bot.entity.position) > 1)
    if (!drop) return
    try {
      await withTimeout(bot.pathfinder.goto(new goals.GoalNear(drop.position.x, drop.position.y, drop.position.z, 1)), 5000)
    } catch (err) {
      if (!fighting) tried.add(drop.id) // out of reach: try the others
    }
  }
}

function dropsNear (radius) {
  return Object.values(bot.entities).some((en) => en.name === 'item' && !unreachableDrops.has(en.id) &&
    en.position.distanceTo(bot.entity.position) < radius)
}

// Leaves drop saplings as they decay, but that takes minutes. So Steve breaks the tree's leaves he
// can reach from the ground (natural ones only; they'd decay anyway) until he has enough saplings.
const LEAVES_TRIED = 30
async function shakeLeaves (tree, kind, sapling, need) {
  const leaves = bot.registry.blocksByName[`${kind}_leaves`]
  if (!leaves) return
  const centre = tree.base[0] || tree.logs[tree.logs.length - 1]
  const found = bot.findBlocks({
    point: centre,
    matching: leaves.id,
    useExtraInfo: (b) => String(b.getProperties().persistent) === 'false' && mayBreak(b),
    maxDistance: 7,
    count: 120
  })
  let tried = 0
  const eyes = () => bot.entity.position.offset(0, 1.62, 0)
  found.sort((a, b) => a.y - b.y) // the low ones first: those are the ones he can reach
  for (const pos of found) {
    if (have(sapling) >= need || tried >= LEAVES_TRIED || (errand && errand.stop)) break
    if (pos.offset(0.5, 0.5, 0.5).distanceTo(eyes()) > REACH_LOG) {
      try {
        await withTimeout(bot.pathfinder.goto(new goals.GoalNear(pos.x, pos.y, pos.z, 3)), 5000)
      } catch (err) { continue }
      if (pos.offset(0.5, 0.5, 0.5).distanceTo(eyes()) > REACH_LOG) continue
    }
    const block = bot.blockAt(pos)
    if (!block || block.name !== leaves.name) continue
    tried++
    try {
      if (bot.heldItem) await bot.unequip('hand') // shears would drop the leaves themselves, not saplings
      await bot.dig(block, true)
    } catch (err) { continue }
  }
  await collectAround(centre, 8)
  console.log(`[body] broke ${tried} ${kind} leaves; has ${have(sapling)} ${sapling}`)
}

// The sapling goes where the trunk stood: one, or four for a 2x2 trunk (dark oak and pale oak
// only grow from four).
async function plantSapling (tree, e) {
  const kind = tree.wood.replace(/_log$/, '')
  const sapling = bot.registry.itemsByName[`${kind}_sapling`]
  const spots = tree.base.filter((p) => bot.blockAt(p)?.boundingBox === 'empty')
  const need = NEEDS_FOUR.has(kind) ? 4 : 1
  if (sapling && spots.length >= need && have(sapling.name) < need) await shakeLeaves(tree, kind, sapling.name, need)
  if (!sapling || spots.length < need || have(sapling.name) < need) { e.unplanted++; return }
  for (const spot of (need === 4 ? spots : spots.slice(0, 1))) {
    try {
      await withTimeout(bot.pathfinder.goto(new goals.GoalNear(spot.x, spot.y, spot.z, 3)), 10000)
      await bot.equip(bot.inventory.items().find((i) => i.name === sapling.name), 'hand')
      await bot.placeBlock(bot.blockAt(spot.offset(0, -1, 0)), new Vec3(0, 1, 0))
    } catch (err) {
      console.log(`[body] couldn't plant a ${sapling.name}: ${err.message}`)
      e.unplanted++
      return
    }
  }
  e.planted++
}

// The right tool for this block if he has one (a shovel for sand, a pickaxe for stone), else
// his bare hand: never a random block or sugar cane, which is no faster and looks silly.
async function holdToolFor (block) {
  const tool = bot.pathfinder.bestHarvestTool(block)
  const bare = block.digTime(null, false, false, false, [], bot.entity.effects)
  const quicker = tool && block.digTime(tool.type, false, false, false, [], bot.entity.effects) < bare
  if (quicker) return bot.equip(tool, 'hand')
  if (bot.heldItem) return bot.unequip('hand')
}

async function pickUpDrops (pos) {
  await sleep(300) // the drop appears a moment after the block breaks
  const centre = pos.offset(0.5, 0.5, 0.5)
  const drops = Object.values(bot.entities).filter((en) => en.name === 'item' && en.position.distanceTo(centre) < 4)
  for (const drop of drops) {
    if (!bot.entities[drop.id]) continue // already picked up on the way to another
    const at = drop.position
    try {
      await withTimeout(bot.pathfinder.goto(new goals.GoalNear(at.x, at.y, at.z, 1)), 5000)
    } catch (err) { /* it fell somewhere he can't get to: leave it */ }
  }
}

// Everything this errand counts: one item, or several (any kind of log).
function haveAll (e) {
  return e.items.reduce((n, item) => n + have(item), 0)
}

function startErrand (msg) {
  if (errand) return { ok: false, message: `already gathering ${errand.item.replace(/_/g, ' ')}` }
  const targets = new Set((msg.blocks || []).filter((n) => bot.registry.blocksByName[n]))
  const items = (msg.items || [msg.item]).filter((n) => bot.registry.itemsByName[n])
  if (!targets.size || !items.length) return { ok: false, message: `can't gather ${msg.item}` }
  const want = Math.max(1, Math.min(Number(msg.count) || 1, 64))
  const how = ['face', 'tree'].includes(msg.how) ? msg.how : 'surface'
  errand = { item: msg.item, items, targets, want, how, start: 0, stop: null, dug: new Set(),
    startY: Math.floor(bot.entity.position.y), trees: 0, planted: 0, unplanted: 0 }
  errand.start = haveAll(errand)
  unreachableDrops.clear()
  zones = (msg.protect || []).map((z) => ({ x: Number(z.x), y: Number(z.y), z: Number(z.z), r: Number(z.r) }))
  following = showing = fighting = null
  refreshProtection()
  console.log(`[body] errand: ${want} ${msg.item} from ${[...targets].join(', ')}`)
  runErrand(errand).catch((err) => finishErrand('error', { error: err.message }))
  return { ok: true, message: `off to gather ${want} ${msg.item.replace(/_/g, ' ')}` }
}

async function runErrand (e) {
  const skip = new Set() // blocks he couldn't get to or break
  let reported = 0
  while (errand === e) {
    if (e.stop) return finishErrand(e.stop)
    const got = haveAll(e) - e.start
    if (got > reported) {
      reported = got
      emit({ type: 'errand_progress', item: e.item, got, want: e.want })
    }
    if (got >= e.want) return finishErrand('done')
    await waitOutFight()
    if (errand !== e) return
    if (dropsNear(10)) await collectAround(bot.entity.position, 10) // anything left lying about
    if (bot.health <= RETREAT_HP) return finishErrand('hurt')
    if (!e.items.some(roomFor)) return finishErrand('full')
    if (Date.now() - protectedAt > PROTECT_EVERY_MS) refreshProtection()
    if (e.how === 'tree') {
      const tree = nextTree(e, skip)
      if (!tree) return finishErrand('none_left')
      console.log(`[body] felling a ${tree.wood.replace(/_/g, ' ')} tree: ${tree.logs.length} logs`)
      // A whole tree, even past the count: half a tree is a floating top.
      if (!await fellTree(tree, e)) for (const log of tree.logs) skip.add(log.toString())
      continue
    }
    const pos = nextTarget(e, skip)
    if (!pos) return finishErrand('none_left')
    const block = bot.blockAt(pos)
    const tool = bot.pathfinder.bestHarvestTool(block)
    if (!block.canHarvest(tool ? tool.type : null)) return finishErrand('need_tool', { block: block.name })
    try {
      await withTimeout(bot.pathfinder.goto(new goals.GoalLookAtBlock(pos, bot.world, { reach: 4 })), 30000)
      if (e.stop) continue
      const now = bot.blockAt(pos)
      if (!now || !e.targets.has(now.name) || !mayBreak(now)) { skip.add(pos.toString()); continue }
      await holdToolFor(now)
      await bot.dig(now, true)
      e.dug.add(pos.toString())
      await pickUpDrops(pos)
    } catch (err) {
      if (fighting) continue // a mob interrupted him: try the same block again afterwards
      if (!e.stop) console.log(`[body] skipping ${block.name} at ${pos}: ${err.message}`)
      skip.add(pos.toString())
    }
  }
}

function finishErrand (reason, extra = {}) {
  const e = errand
  if (!e) return
  errand = null
  resume() // standing still, or following whoever just called him back
  const got = Math.max(0, haveAll(e) - e.start)
  console.log(`[body] errand ${reason}: ${got} of ${e.want} ${e.item}`)
  const trees = e.how === 'tree' ? { trees: e.trees, planted: e.planted, unplanted: e.unplanted } : {}
  emit({ type: 'errand_done', reason, item: e.item, got, want: e.want, ...trees, ...extra })
}

function stopErrand () {
  if (!errand) return { ok: true, message: 'not on an errand' }
  errand.stop = 'stopped'
  bot.pathfinder.setGoal(null) // the walk he's on fails at once, and the errand ends
  return { ok: true, message: `stopped gathering ${errand.item.replace(/_/g, ' ')}` }
}

// Put Steve's stacks of these items into the chest (or barrel) at x, y, z.
async function deposit (msg) {
  const pos = new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z))
  const block = bot.blockAt(pos)
  if (!block) return { ok: false, reason: 'far', message: 'the storage chest is too far away' }
  if (!CONTAINERS.has(block.name)) return { ok: false, message: `the storage chest is gone (there's ${block.name.replace(/_/g, ' ')} there now)` }
  following = showing = fighting = null
  try {
    await withTimeout(bot.pathfinder.goto(new goals.GoalLookAtBlock(pos, bot.world, { reach: 4 })), 30000)
  } catch (err) {
    return { ok: false, reason: 'far', message: "couldn't walk to the storage chest" }
  }
  const before = Object.fromEntries((msg.items || []).map((n) => [n, have(n)]))
  const box = await withTimeout(bot.openContainer(bot.blockAt(pos)), 5000)
  try {
    for (const name of msg.items || []) {
      const item = bot.registry.itemsByName[name]
      if (!item || !before[name]) continue
      try {
        await box.deposit(item.id, null, before[name])
      } catch (err) { /* chest full: keep the rest */ }
    }
  } finally {
    box.close()
  }
  const stored = {}
  const left = {}
  for (const [name, n] of Object.entries(before)) {
    if (n - have(name) > 0) stored[name] = n - have(name)
    if (have(name) > 0) left[name] = have(name)
  }
  const list = (o) => Object.entries(o).map(([n, c]) => `${c} ${n.replace(/_/g, ' ')}`).join(', ')
  if (!Object.keys(stored).length) return { ok: false, message: 'the storage chest is full', stored, left }
  return { ok: true, message: `put ${list(stored)} in the storage chest` + (Object.keys(left).length ? `; it's full, so Steve still has ${list(left)}` : ''), stored, left }
}

// ---- crafting ----

const CRAFT_RADIUS = 32 // a crafting table "nearby"
const CRAFT_DEPTH = 3 // pickaxe <- sticks <- planks <- logs

// Make `count` of this item at the table, crafting missing parts first. True if he has them now.
async function craftWithParts (name, count, table, depth) {
  const item = bot.registry.itemsByName[name]
  if (!item) return false
  if (have(name) >= count) return true
  const ready = bot.recipesFor(item.id, null, count - have(name), table)
  if (ready.length) {
    const r = ready[0]
    await bot.craft(r, Math.ceil((count - have(name)) / r.result.count), table)
    return have(name) >= count
  }
  if (depth <= 0) return false
  // No recipe he has everything for: try each way to make it, making what's missing for it first.
  for (const r of bot.recipesAll(item.id, null, table)) {
    const times = Math.ceil((count - have(name)) / r.result.count)
    const needs = r.delta.filter((d) => d.count < 0).map((d) => ({ name: bot.registry.items[d.id]?.name, n: -d.count * times }))
    if (needs.some((d) => !d.name)) continue
    let ok = true
    for (const d of needs) {
      if (!await craftWithParts(d.name, d.n, table, depth - 1)) { ok = false; break }
    }
    if (!ok) continue
    const now = bot.recipesFor(item.id, null, count - have(name), table)
    if (now.length) {
      await bot.craft(now[0], Math.ceil((count - have(name)) / now[0].result.count), table)
      if (have(name) >= count) return true
    }
  }
  return have(name) >= count
}

async function craft (msg) {
  let table
  if (msg.x !== undefined) {
    table = bot.blockAt(new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z)))
    if (!table) return { ok: false, reason: 'far', message: 'the crafting table is too far away' }
    if (table.name !== 'crafting_table') return { ok: false, reason: 'no_table', message: 'the crafting table is gone' }
  } else {
    table = bot.findBlock({ matching: bot.registry.blocksByName.crafting_table.id, maxDistance: CRAFT_RADIUS })
    if (!table) return { ok: false, reason: 'no_table', message: 'there is no crafting table nearby' }
  }
  const where = { x: table.position.x, y: table.position.y, z: table.position.z }
  following = showing = fighting = null
  try {
    await withTimeout(bot.pathfinder.goto(new goals.GoalLookAtBlock(table.position, bot.world, { reach: 4 })), 30000)
  } catch (err) {
    return { ok: false, reason: 'far', message: "couldn't walk to the crafting table", table: where }
  }
  table = bot.blockAt(table.position)
  for (const name of msg.items || []) {
    try {
      if (await craftWithParts(name, 1, table, CRAFT_DEPTH)) {
        console.log(`[body] crafted ${name}`)
        return { ok: true, item: name, message: `made a ${name.replace(/_/g, ' ')} at the crafting table`, table: where }
      }
    } catch (err) {
      console.log(`[body] crafting ${name} failed: ${err.message}`)
    }
  }
  return { ok: false, reason: 'missing', message: "hasn't got the materials", table: where }
}

// The chest (or barrel) a player is looking at, or else the nearest one next to them.
function lookTarget (msg) {
  const target = playerEntity(msg.username)
  if (target.error) return { ok: false, message: target.error }
  let block = bot.blockAtEntityCursor(target.entity, 6)
  if (!block || !CONTAINERS.has(block.name)) {
    const ids = [...CONTAINERS].map((n) => bot.registry.blocksByName[n]).filter(Boolean).map((b) => b.id)
    const pos = bot.findBlocks({ point: target.entity.position, matching: ids, maxDistance: 4, count: 1 })[0]
    block = pos ? bot.blockAt(pos) : null
  }
  if (!block) return { ok: false, message: `no chest or barrel next to ${target.username}` }
  const { x, y, z } = block.position
  return { ok: true, message: `${block.name.replace(/_/g, ' ')} at ${x} ${y} ${z}`, block: { name: block.name, x, y, z } }
}

function act (msg) {
  if (errand && ['stay', 'come_to', 'follow', 'show'].includes(msg.cmd)) {
    errand.stop = 'stopped'
  }
  if (msg.cmd === 'gather') return startErrand(msg)
  if (msg.cmd === 'stop_work') return stopErrand()
  if (msg.cmd === 'deposit') return deposit(msg)
  if (msg.cmd === 'craft') return craft(msg)
  if (msg.cmd === 'look_target') return lookTarget(msg)
  if (msg.cmd === 'stay') {
    following = showing = fighting = null
    bot.pathfinder.setGoal(null)
    return { ok: true, message: 'stopped and staying put' }
  }
  if (msg.cmd === 'scout') return scout(msg)
  if (msg.cmd === 'gesture') {
    gesture(msg).catch((err) => console.log('[body] gesture failed:', err.message))
    return { ok: true, message: `gesture ${msg.kind}` }
  }
  if (msg.cmd === 'door') return useDoorOnRequest(msg)
  if (msg.cmd === 'world') {
    return { ok: true, message: 'ok', time: bot.time.timeOfDay, raining: bot.isRaining, thunder: isThundering(), dimension: bot.game.dimension }
  }
  if (msg.cmd === 'guard') {
    spare.clear()
    for (const name of msg.spare || []) spare.add(String(name))
    return { ok: true, message: spare.size ? `leaving ${[...spare].join(', ')} for the players` : 'guarding' }
  }
  const target = playerEntity(msg.username)
  if (target.error) return { ok: false, message: target.error }
  const distance = Math.round(bot.entity.position.distanceTo(target.entity.position))
  if (msg.cmd === 'show') {
    const pos = new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z))
    showing = { pos, username: target.username, until: Date.now() + 45000 }
    fighting = null
    following = target.username
    resume()
    return { ok: true, message: `walking over to show ${target.username}` }
  }
  if (msg.cmd === 'come_to') {
    // Come over and stay with them (guarding them too) until told to stay or wait.
    following = target.username
    showing = fighting = null
    bot.pathfinder.setGoal(new goals.GoalFollow(target.entity, 2), true)
    return { ok: true, message: `walking to ${target.username}, ${distance} blocks away, and staying with them` }
  }
  if (msg.cmd === 'nearby') return nearbyMobs(target)
  if (msg.cmd === 'follow') {
    following = target.username
    showing = fighting = null
    bot.pathfinder.setGoal(new goals.GoalFollow(target.entity, 2), true)
    return { ok: true, message: `following ${target.username}, ${distance} blocks away` }
  }
  return { ok: false, message: `unknown action ${msg.cmd}` }
}

async function handle (msg) {
  if (msg.id !== undefined) {
    let result
    try {
      result = bot && bot.entity ? await act(msg) : { ok: false, message: 'not in the world right now' }
    } catch (e) {
      result = { ok: false, message: e.message }
    }
    emit({ type: 'result', id: msg.id, ...result })
    return
  }
  if (!bot || !bot.entity) return
  switch (msg.cmd) {
    case 'chat':
      bot.chat(String(msg.text).slice(0, 256))
      break
    case 'whisper':
      bot.whisper(String(msg.username), String(msg.text).slice(0, 200))
      break
    default:
      console.log('[body] unknown command', msg)
  }
}

net.createServer((sock) => {
  brains.add(sock)
  console.log('[body] brain connected')
  let buf = ''
  sock.on('data', (chunk) => {
    buf += chunk
    let i
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim()
      buf = buf.slice(i + 1)
      if (!line) continue
      let msg
      try { msg = JSON.parse(line) } catch (e) { console.log('[body] bad message', line); continue }
      handle(msg).catch((e) => console.log('[body] command failed', e.message))
    }
  })
  sock.on('close', () => brains.delete(sock))
  sock.on('error', () => brains.delete(sock))
}).listen(cfg.linkPort, cfg.linkHost, () => {
  console.log(`[body] link listening on ${cfg.linkHost}:${cfg.linkPort}`)
  startBot()
})
