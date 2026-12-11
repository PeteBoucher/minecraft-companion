// Being a buddy: following, showing a find, guarding the player and fighting for them.

const { Vec3 } = require('vec3')
const { goals } = require('mineflayer-pathfinder')
const steve = require('./steve')
const { become, endFight, watchShowing, withWhom } = require('./activity')
const { emit } = require('./link')
const { playerEntity, withPlayer } = require('./players')
const { every } = require('./util')
const { holdBestWeapon } = require('./weapons')

const NOT_MOBS = new Set(['player', 'projectile', 'other', 'object', 'orb', 'living']) // living = armour stands
// minecraft-data types these as plain 'mob', but they attack players
const ALSO_HOSTILE = new Set(['ghast', 'magma_cube', 'phantom', 'shulker', 'slime', 'ender_dragon', 'hoglin'])

function nearbyMobs (target, radius = 24) {
  const counts = { hostile: {}, other: {} }
  for (const e of Object.values(steve.bot.entities)) {
    if (e === steve.bot.entity || NOT_MOBS.has(e.type) || !e.name) continue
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

let lastHit = 0
const spare = new Set() // the player's defeat-challenge mobs: theirs to defeat, not Steve's
const unreachable = new Map() // entity id -> { at, tries }: when Steve last gave up reaching it, and how often
// Hostile, but hitting them makes things worse (explosions, angry endermen and piglins) or they're bosses.
const NEVER_ATTACK = new Set(['creeper', 'enderman', 'zombified_piglin', 'piglin', 'warden', 'ender_dragon', 'wither', 'ghast', 'phantom', 'shulker'])

function installBuddy () {
  steve.bot.on('physicsTick', companionTick)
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
  const name = withWhom()
  const buddy = name && playerEntity(name)
  return buddy && buddy.entity ? buddy.entity : null
}

// Asked to help fight ("help me fight the pillagers"): he takes on every hostile mob within
// DEFEND_RADIUS of the player, not just the ones about to hit them, until it's quiet. One he can't
// get to (on a roof, behind a wall) he tries again after a few seconds, up to DEFEND_TRIES times.
const DEFEND_RADIUS = 32
const DEFEND_RETRY_MS = 8000
const DEFEND_TRIES = 3
const DEFEND_QUIET_MS = 10000 // nothing left to fight for this long: all clear
const DEFEND_MAX_MS = 5 * 60 * 1000
let defending = null // { username, since, quietSince }

// How far he'll go: from his spot to a fight, and from the player before he drops it. Defending,
// both reach past the furthest mob he looks for (a mob 30 out on the far side was picked, dropped
// at the leash, and picked again, so it was never all clear).
const chaseMax = () => (defending ? DEFEND_RADIUS + 8 : CHASE_MAX)
const leash = () => (defending ? DEFEND_RADIUS + 8 : BUDDY_LEASH)
const isDefending = () => Boolean(defending)

function couldNotReach (mob) {
  const tries = (unreachable.get(mob.id)?.tries ?? 0) + 1
  unreachable.set(mob.id, { at: Date.now(), tries })
}

// He couldn't reach it lately (a skeleton up on a cliff): leave it be for now. Normally that's 30
// seconds; defending, a few seconds, and for good after a few tries.
function gaveUpOn (mob) {
  const tried = unreachable.get(mob.id)
  if (!tried) return false
  if (defending) return tried.tries >= DEFEND_TRIES || Date.now() - tried.at < DEFEND_RETRY_MS
  return Date.now() - tried.at < 30000
}

// On an errand: the nearest hostile mob close enough to Steve to be a danger to him.
function threatToSteve () {
  const me = steve.bot.entity.position
  let best = null
  for (const e of Object.values(steve.bot.entities)) {
    if (!e.name || !isHostile(e) || gaveUpOn(e)) continue
    const d = e.position.distanceTo(me)
    if (d < GUARD_STEVE && (!best || d < best.d)) best = { e, d }
  }
  return best && best.e
}

// The hostile mob most threatening to the player Steve is with: the one closest to them.
function findThreat () {
  const buddy = guardedPlayer()
  if (!buddy) return null
  const me = steve.bot.entity.position
  let best = null
  for (const e of Object.values(steve.bot.entities)) {
    if (!e.name || !isHostile(e) || spare.has(e.name) || gaveUpOn(e)) continue
    const d = e.position.distanceTo(me)
    const toBuddy = e.position.distanceTo(buddy.position)
    const near = defending ? toBuddy < DEFEND_RADIUS
      : toBuddy < (RANGED.has(e.name) ? GUARD_RANGED : GUARD_MELEE) || d < GUARD_STEVE
    if (near && d < chaseMax() && (!best || toBuddy < best.toBuddy)) best = { e, toBuddy }
  }
  return best && best.e
}

function stay () {
  become('idle')
  return { ok: true, message: 'stopped and staying put' }
}

// Walk over to a find, wait for the player there, then follow them again.
function show (msg) {
  return withPlayer(msg, (target) => {
    const pos = new Vec3(Math.floor(msg.x), Math.floor(msg.y), Math.floor(msg.z))
    become('showing', { pos, username: target.username, until: Date.now() + 45000 })
    return { ok: true, message: `walking over to show ${target.username}` }
  })
}

// Come over and stay with them (guarding them too) until told to stay or wait.
const comeTo = (msg) => followPlayer(msg, (name, d) => `walking to ${name}, ${d} blocks away, and staying with them`)
const follow = (msg) => followPlayer(msg, (name, d) => `following ${name}, ${d} blocks away`)

function followPlayer (msg, says) {
  return withPlayer(msg, (target) => {
    const distance = Math.round(steve.bot.entity.position.distanceTo(target.entity.position))
    become('following', { username: target.username })
    return { ok: true, message: says(target.username, distance) }
  })
}

// {cmd: "defend", username}: help them fight what's around them; then {type: "all_clear", username, left}.
function defend (msg) {
  return withPlayer(msg, (target) => {
    become('following', { username: target.username })
    unreachable.clear() // a fresh start on the ones he gave up on before
    defending = { username: target.username, since: Date.now(), quietSince: null }
    return { ok: true, message: `helping ${target.username} fight: ${nearbyMobs(target, DEFEND_RADIUS).message}` }
  })
}

// Defending ends when it's been quiet a while (or he's been at it too long, or was sent elsewhere).
function watchDefending (now) {
  if (!defending) return
  if (withWhom() !== defending.username) { defending = null; return }
  if (steve.fighting || findThreat()) { defending.quietSince = null; return }
  defending.quietSince ??= now
  if (now - defending.quietSince < DEFEND_QUIET_MS && now - defending.since < DEFEND_MAX_MS) return
  const buddy = guardedPlayer()
  const left = buddy ? Object.values(steve.bot.entities).filter((e) => e.name && isHostile(e) && !spare.has(e.name) &&
    e.position.distanceTo(buddy.position) < DEFEND_RADIUS).length : 0
  console.log(`[body] all clear around ${defending.username} (${left} left he couldn't reach)`)
  emit({ type: 'all_clear', username: defending.username, left })
  defending = null
}

function guard (msg) {
  spare.clear()
  for (const name of msg.spare || []) spare.add(String(name))
  return { ok: true, message: spare.size ? `leaving ${[...spare].join(', ')} for the players` : 'guarding' }
}

// Four times a second: keep fighting, or look for a fight worth having.
const companionTick = every(250, () => {
  if (steve.fighting) return keepFighting()
  if (!steve.retreating) {
    // Out on his own he has nobody to guard, but he stands up for himself (the errand waits).
    const mine = steve.errand && threatToSteve()
    const theirs = !mine && withWhom() && findThreat()
    if (mine) return takeOn(mine, `defending himself from ${mine.name}`)
    if (theirs) return takeOn(theirs, `fighting ${theirs.name}`)
  }
  watchShowing(Date.now())
  watchDefending(Date.now())
})

function takeOn (mob, what) {
  steve.fighting = mob
  holdBestWeapon()
  console.log(`[body] ${what}`)
  steve.bot.pathfinder.setGoal(new goals.GoalFollow(mob, 1), true)
}

function keepFighting () {
  const mob = steve.fighting
  const me = steve.bot.entity.position
  const buddy = guardedPlayer()
  const gone = !steve.bot.entities[mob.id] || mob.position.distanceTo(me) > chaseMax() ||
    (buddy && buddy.position.distanceTo(me) > leash())
  if (gone) return endFight()
  if (mob.position.distanceTo(me) < 3.2) {
    steve.bot.lookAt(mob.position.offset(0, mob.height * 0.8, 0), true).catch(() => {})
    const now = Date.now()
    if (now - lastHit > 650) { lastHit = now; steve.bot.attack(mob) } // sword cooldown
  }
}

module.exports = { comeTo, couldNotReach, defend, follow, guard, guardedPlayer, installBuddy, isDefending, nearbyMobs, show, stay }
