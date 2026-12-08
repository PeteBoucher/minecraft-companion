// The companion's body: a mineflayer bot that relays game events to the Python
// brain and performs the actions it sends back. No decisions are made here.
//
// Link protocol: newline-delimited JSON over TCP on BODY_HOST:BODY_PORT.
//   body -> brain: {type: "hello", username} to a newly connected brain, if the bot is already in the game
//                  {type: "spawn" | "chat" | "whisper" | "player_joined" | "player_left" | "disconnected", ...}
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
  // 'offline' for an offline-mode server; 'microsoft' when Steve has his own account (online-mode=true).
  // With 'microsoft', the first start prints a sign-in code; the token is then cached in body/.auth.
  auth: (process.env.MC_AUTH || 'offline').trim().toLowerCase(),
  linkHost: process.env.BODY_HOST || '127.0.0.1',
  linkPort: Number(process.env.BODY_PORT || 7790),
}
if (!['offline', 'microsoft'].includes(cfg.auth)) {
  console.error(`[body] MC_AUTH must be 'offline' or 'microsoft', not '${process.env.MC_AUTH}'`)
  process.exit(1)
}
// The cached Microsoft sign-in lets anyone who reads it play as Steve's account: keep it to this user.
const AUTH_DIR = path.join(__dirname, '.auth')
fs.mkdirSync(AUTH_DIR, { recursive: true, mode: 0o700 })
fs.chmodSync(AUTH_DIR, 0o700)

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
    auth: cfg.auth,
    profilesFolder: AUTH_DIR,
  })

  bot.loadPlugin(pathfinder)

  let movementsReady = false
  bot.on('spawn', () => {
    if (movementsReady) {
      // Back from dying: the old fight is over and the follow goal points at stale entities.
      fighting = null
      retreating = false
      resume()
      emit({ type: 'spawn', username: bot.username, respawn: true })
      return
    }
    movementsReady = true
    // Steve is a guest in our world: never break or place blocks while pathing.
    const moves = new Movements(bot)
    moves.canDig = false
    moves.scafoldingBlocks = []
    moves.maxDropDown = 6 // enough to hop out of a tree; costs a little fall damage
    // mineflayer-pathfinder 2.4.5 can't path through doors: canOpenDoors only covers fence gates, and
    // a door's upper half counts as a wall to dig through. So plan as if wooden doors were open
    // (they count as walk-through, like carpets) and let openDoorsOnTheWay() open them for real.
    moves.canOpenDoors = true // still useful for fence gates
    for (const id of woodenDoorIds()) moves.carpets.add(id)
    bot.pathfinder.setMovements(moves)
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
      if (r.status === 'noPath' || r.status === 'timeout') {
        bot.pathfinder.setGoal(null)
        emit({ type: 'path_failed', reason: r.status })
      }
    })
    console.log(`[body] spawned as ${bot.username}`)
    if (bot.username !== cfg.username) {
      // With a Microsoft account the name comes from the account; the brain adopts it from this event.
      console.log(`[body] note: in-game name is ${bot.username}, not BOT_NAME=${cfg.username}; set BOT_NAME to match`)
    }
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

function useDoor (door, key, now) {
  lastDoorUse.set(key, now)
  bot.activateBlock(door).catch(() => {})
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
    if (doorAhead(pos, 6) || !clearOf(pos) || !ready(key)) continue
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
    if (!door || door.getProperties().half !== 'lower' || isOpen(door) || !ready(key)) continue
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
  if (equipping) return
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
// that players place are "persistent"; leaves that grew with the tree aren't.
function inTree (pos) {
  for (let dy = 0; dy <= 7; dy++) {
    for (let dx = -2; dx <= 2; dx++) {
      for (let dz = -2; dz <= 2; dz++) {
        const b = bot.blockAt(pos.offset(dx, dy, dz))
        if (b && b.name.endsWith('_leaves') && String(b.getProperties().persistent) === 'false') return true
      }
    }
  }
  return false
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

function act (msg) {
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
  if (bot && bot.entity) sock.write(JSON.stringify({ type: 'hello', username: bot.username }) + '\n') // in case the brain missed the spawn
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
